from decimal import InvalidOperation
from hashlib import sha256

from flask import current_app, jsonify, render_template, request
from redis.exceptions import RedisError

from app.dashboard import dashboard_bp
from app.dashboard.routes.sales_xyz_drilldown import current_owner_visibility, redis_client
from app.services import sales_abc_xyz_matrix as report
from app.utils.decorators import require_report_access

REPORT = '/sales-abc-xyz-matrix'


@dashboard_bp.route(REPORT)
@require_report_access(REPORT)
def sales_abc_xyz_matrix_page():
    start, end = report.defaults()
    return render_template('sales_abc_xyz_matrix.html', start=start, end=end, report=report)


@dashboard_bp.route('/api/sales-abc-xyz-matrix/<segment>')
@require_report_access(REPORT)
def sales_abc_xyz_matrix_data(segment):
    if segment not in ('matrix', 'options', 'discrepancies'):
        return jsonify(message='Unknown report segment.'), 404
    try:
        filters, *settings = report.parse(request.args)
        filters['owner_visibility'] = current_owner_visibility()
        if segment == 'discrepancies':
            response = jsonify(data=report.discrepancies(filters, request.args))
            response.headers['Cache-Control'] = 'no-store'
            return response
        field = request.args.get('field')
        if segment == 'options' and field not in report.FILTERS:
            raise ValueError('Choose a valid filter.')
        digest = sha256(current_app.json.dumps((filters, settings, field), sort_keys=True).encode()).hexdigest()
        key = f'sales-abc-xyz-matrix:v3:{segment}:{digest}'
        refresh = request.args.get('refresh') == '1'
        try:
            cached = None if refresh else redis_client.get(key)
        except RedisError:
            cached = None
        if cached is not None:
            response = current_app.response_class(cached, mimetype='application/json')
        else:
            with report.sales.source_cursor() as cursor:
                data = (report.sales.options(cursor, filters, field) if segment == 'options'
                        else report.matrix(cursor, filters, *settings))
            if segment == 'matrix':
                report.enrich_inventory(data, filters, settings[0])
            response = jsonify(data=data)
            try:
                redis_client.set(key, response.get_data(as_text=True), ex=3600, nx=not refresh)
            except RedisError:
                current_app.logger.debug('Matrix cache write failed', exc_info=True)
        response.headers['Cache-Control'] = 'no-store'
        return response
    except PermissionError as error:
        return jsonify(message=str(error)), 401
    except InvalidOperation:
        return jsonify(message='Enter numeric classification thresholds.'), 400
    except ValueError as error:
        return jsonify(message=str(error)), 400
    except report.sales.SourceDataError as error:
        return jsonify(message=str(error)), 422
    except Exception:
        current_app.logger.exception('ABC × XYZ Matrix request failed')
        return jsonify(message='External sales data is temporarily unavailable. Please retry.'), 503
