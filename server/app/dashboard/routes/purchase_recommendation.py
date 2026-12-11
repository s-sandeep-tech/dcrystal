from flask import current_app, jsonify, render_template, request
from flask_jwt_extended import get_jwt_identity
from sqlalchemy.exc import SQLAlchemyError

from app.dashboard import dashboard_bp
from app.extensions import db
from app.models.auth import User
from app.models.snapshots import BranchAuthoritySnapshot
from app.services import purchase_recommendation as report
from app.services import sales_xyz_drilldown as abc
from app.utils.access_policy import effective_roles
from app.utils.decorators import require_report_access

REPORT = '/purchase-recommendation'
PURCHASE_PLAN = '/sales-stock-composition-analysis-for-purchase-plan'


def apply_visibility(filters):
    actor = db.session.get(User, int(get_jwt_identity()))
    if actor is None or not actor.is_active:
        raise PermissionError('Session expired. Please sign in again.')
    roles = effective_roles(actor)
    filters['owner_visibility'] = abc.owner_visibility(roles, actor.user_id)
    # Match the purchase plan's branch restriction, using current user roles.
    if 'SHOWROOM_MANAGER' in roles and not roles.intersection({'ADMIN', 'MANAGER_2', 'MANAGER-BIC', 'TSK_DIRECTOR'}):
        try:
            employee = int(actor.user_id)
        except (ValueError, TypeError):
            employee = None
        allowed = {str(r.branch_id) for r in BranchAuthoritySnapshot.query.filter_by(emp_code=employee).all()
                   if employee is not None and r.branch_id is not None} if employee is not None else set()
        if 'branch_id' in filters['selections']:
            allowed &= set(filters['selections']['branch_id'])
        else:
            allowed -= set(filters['all_selections'].get('branch_id', []))
        filters['all_selections'].pop('branch_id', None)
        # Empty allowed sets must never become an unrestricted query.
        filters['selections']['branch_id'] = sorted(allowed) or ['__no_authorized_branches__']
    return filters


@dashboard_bp.route(REPORT)
@require_report_access(REPORT)
@require_report_access('/sales-xyz-drilldown')
@require_report_access(PURCHASE_PLAN)
def purchase_recommendation_page():
    start, end = abc.defaults()
    return render_template('purchase_recommendation.html', start=start, end=end, unread_count=0)


@dashboard_bp.route('/api/purchase-recommendation/branches')
@require_report_access(REPORT)
@require_report_access('/sales-xyz-drilldown')
@require_report_access(PURCHASE_PLAN)
def purchase_recommendation_branches():
    try:
        filters, settings, _ = report.parse_request(request.args)
        # Clear caller choice BEFORE restoring the user's permitted branch scope.
        filters['selections'].pop('branch_id', None)
        filters['all_selections'].pop('branch_id', None)
        apply_visibility(filters)
        warning = None
        try:
            with abc.source_cursor() as cur:
                options = report.branch_options(cur, filters, settings)
        except Exception:
            current_app.logger.warning('Purchase recommendation branch names: using synced stock fallback')
            options = report.local_branch_options(filters)
            warning = 'Branch names from synced stock. Live sales branch lookup is unavailable; product filters may reduce the actual results.'
        response = jsonify(data={'options': options, 'warning': warning})
        response.headers['Cache-Control'] = 'no-store'
        return response
    except PermissionError as error:
        return jsonify(message=str(error)), 401
    except ValueError as error:
        return jsonify(message=str(error)), 400
    except Exception:
        db.session.rollback()
        current_app.logger.exception('Purchase recommendation branch options failed')
        return jsonify(message='Branch names are temporarily unavailable. Retry the branch list.'), 503


@dashboard_bp.route('/api/purchase-recommendation')
@require_report_access(REPORT)
@require_report_access('/sales-xyz-drilldown')
@require_report_access(PURCHASE_PLAN)
def purchase_recommendation_data():
    try:
        filters, settings, parent = report.parse_request(request.args)
        branch_row, branch_page = report.parse_branch_page(request.args, filters, parent)
        apply_visibility(filters)
        with abc.source_cursor() as cur:
            sales = report.fetch_sales(cur, filters, settings)
        try:
            stock, stock_date, stock_error = report.fetch_stock(filters)
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception('Purchase recommendation stock read failed')
            stock, stock_date, stock_error = [], None, 'Stock source unavailable. Stock and purchase quantities cannot be calculated.'
        data = report.build_report(sales, stock, filters, settings, parent, stock_date, stock_error,
                                   branch_row=branch_row, branch_page=branch_page)
        response = jsonify(data=data)
        response.headers['Cache-Control'] = 'no-store'
        return response
    except PermissionError as error:
        return jsonify(message=str(error)), 401
    except (ValueError, OverflowError) as error:
        return jsonify(message=str(error)), 400
    except abc.SourceDataError as error:
        return jsonify(message=str(error)), 422
    except Exception:
        db.session.rollback()
        current_app.logger.exception('Purchase recommendation read failed')
        return jsonify(message='Sales data is temporarily unavailable. Retry the report.'), 503
