from datetime import datetime
from zoneinfo import ZoneInfo
import logging

from flask import jsonify, render_template, request, session
from flask_jwt_extended import jwt_required
from sqlalchemy import case, func, or_

from app.dashboard import dashboard_bp
from app.extensions import db
from app.models import DesignVariantSupplierMappingSnapshot, Notification
from app.utils.decorators import require_report_access
from app.utils.design_images import lookup_design_image_urls
from app.utils.sync_tasks import get_external_db_connection

logger = logging.getLogger(__name__)

# Status integer mapping for ext_view.vw_design_variant_supplier_mapping.status
STATUS_PENDING_TO_ACCEPT = 0
STATUS_ACCEPTED = 100
STATUS_REJECTED = 90
STATUS_REMOVED = -10


def _split_filter_values(value):
    return [v.strip() for v in (value or '').split(',') if v.strip()]


def _apply_multi_filter(query, column, value):
    values = _split_filter_values(value)
    if not values:
        return query
    if len(values) == 1:
        return query.filter(column == values[0])
    return query.filter(column.in_(values))


def _apply_unknown_aware_filter(query, column, value):
    if value == 'Unknown':
        return query.filter(or_(column.is_(None), column == ''))
    return query.filter(column == value)


def _extract_filter_params():
    return {
        'search': request.args.get('search', '').strip(),
        'location': request.args.get('location', ''),
        'division': request.args.get('division', ''),
        'group': request.args.get('group', ''),
        'purity': request.args.get('purity', ''),
        'classification': request.args.get('classification', ''),
        'make': request.args.get('make', ''),
        'collection': request.args.get('collection', ''),
        'section': request.args.get('section', ''),
        'party': request.args.get('party', ''),
        'classification_owner': request.args.get('classification_owner', ''),
        'make_owner': request.args.get('make_owner', ''),
        'collection_owner': request.args.get('collection_owner', ''),
    }


def _apply_filters(query, params):
    M = DesignVariantSupplierMappingSnapshot
    query = query.filter(or_(M.status.is_(None), M.status != STATUS_REMOVED))
    search = params['search']
    if search:
        like_term = f"%{search}%"
        query = query.filter(
            M.party.ilike(like_term)
            | M.collection.ilike(like_term)
            | M.section.ilike(like_term)
            | M.classification_owner.ilike(like_term)
            | M.make_owner.ilike(like_term)
            | M.collection_owner.ilike(like_term)
            | M.design_no.ilike(like_term)
            | M.design_name.ilike(like_term)
        )

    # Note: `location` is not present in ext_view.vw_design_variant_supplier_mapping;
    # accepted gracefully as a no-op if passed by the UI.
    filter_map = (
        (M.division, params['division']),
        (M.group_name, params['group']),
        (M.purity, params['purity']),
        (M.classification, params['classification']),
        (M.make, params['make']),
        (M.collection, params['collection']),
        (M.section, params['section']),
        (M.party, params['party']),
        (M.classification_owner, params['classification_owner']),
        (M.make_owner, params['make_owner']),
        (M.collection_owner, params['collection_owner']),
    )
    for column, value in filter_map:
        query = _apply_multi_filter(query, column, value)
    return query


def _get_distinct_options(column):
    M = DesignVariantSupplierMappingSnapshot
    return [
        r[0]
        for r in db.session.query(column)
        .filter(
            or_(M.status.is_(None), M.status != STATUS_REMOVED),
            column.isnot(None),
            column != '',
        )
        .distinct()
        .order_by(column)
        .all()
        if r[0]
    ]


def _build_filter_options():
    M = DesignVariantSupplierMappingSnapshot
    return {
        'locations': [],
        'divisions': _get_distinct_options(M.division),
        'groups': _get_distinct_options(M.group_name),
        'purities': [str(v) for v in _get_distinct_options(M.purity)],
        'classifications': _get_distinct_options(M.classification),
        'makes': _get_distinct_options(M.make),
        'collections': _get_distinct_options(M.collection),
        'sections': _get_distinct_options(M.section),
        'parties': _get_distinct_options(M.party),
        'classification_owners': _get_distinct_options(M.classification_owner),
        'make_owners': _get_distinct_options(M.make_owner),
        'collection_owners': _get_distinct_options(M.collection_owner),
    }


def _agg_columns():
    M = DesignVariantSupplierMappingSnapshot
    return [
        func.count(func.distinct(M.design_uid)).label('total_designs'),
        func.count(func.distinct(case((M.status == STATUS_ACCEPTED, M.design_uid), else_=None))).label('accepted_designs'),
        func.count(func.distinct(case((M.status == STATUS_PENDING_TO_ACCEPT, M.design_uid), else_=None))).label('pending_designs'),
        func.count(func.distinct(case((M.status == STATUS_REJECTED, M.design_uid), else_=None))).label('rejected_designs'),
        func.coalesce(func.avg(M.average_delivery_days), 0).label('avg_delivery_days'),
    ]


def _compute_stats(params):
    agg_q = _apply_filters(db.session.query(*_agg_columns()), params)
    aggs = agg_q.first()

    total = int(aggs.total_designs or 0) if aggs else 0
    accepted = int(aggs.accepted_designs or 0) if aggs else 0
    pending = int(aggs.pending_designs or 0) if aggs else 0
    rejected = int(aggs.rejected_designs or 0) if aggs else 0
    avg_days = float(aggs.avg_delivery_days or 0) if aggs else 0.0

    def _pct(val):
        if total <= 0:
            return 0.0
        return min(100.0, round((val / total) * 100, 1))

    return {
        'total_designs': f"{total:,}",
        'total_designs_raw': total,
        'accepted_designs': f"{accepted:,}",
        'accepted_perc': _pct(accepted),
        'pending_designs': f"{pending:,}",
        'pending_perc': _pct(pending),
        'rejected_designs': f"{rejected:,}",
        'rejected_perc': _pct(rejected),
        'avg_delivery_days': f"{avg_days:,.1f}",
    }


def _resolve_drilldown(params, parent_level=None, parent_value=None, grandparent_value=None):
    M = DesignVariantSupplierMappingSnapshot
    base_query = db.session.query(M)

    if parent_level == 'party':
        group_cols = [M.party, M.collection]
        level = 'collection'
        if parent_value is not None:
            base_query = _apply_unknown_aware_filter(base_query, M.party, parent_value)
    elif parent_level == 'collection':
        group_cols = [M.party, M.collection, M.section]
        level = 'section'
        if parent_value is not None:
            base_query = _apply_unknown_aware_filter(base_query, M.collection, parent_value)
        if grandparent_value:
            base_query = _apply_unknown_aware_filter(base_query, M.party, grandparent_value)
    else:
        if not params['party']:
            group_cols = [M.party]
            level = 'party'
        elif not params['collection']:
            group_cols = [M.party, M.collection]
            level = 'collection'
        else:
            group_cols = [M.party, M.collection, M.section]
            level = 'section'

    return base_query, group_cols, level


def _fetch_rows(params, page, per_page, parent_level=None, parent_value=None, grandparent_value=None):
    base_query, group_cols, level = _resolve_drilldown(
        params,
        parent_level=parent_level,
        parent_value=parent_value,
        grandparent_value=grandparent_value,
    )
    main_q = base_query.with_entities(*(group_cols + _agg_columns()))
    main_q = _apply_filters(main_q, params)
    main_q = main_q.group_by(*group_cols).order_by(*group_cols)

    pagination = main_q.paginate(page=page, per_page=per_page, error_out=False)

    processed_rows = []
    for r in pagination.items:
        processed_rows.append({
            'party': r[0] or 'Unknown',
            'collection': (r[1] or 'Unknown') if level in ('collection', 'section') else '',
            'section': (r[2] or 'Unknown') if level == 'section' else '',
            'level': level,
            'total_designs': int(r.total_designs or 0),
            'accepted_designs': int(r.accepted_designs or 0),
            'pending_designs': int(r.pending_designs or 0),
            'rejected_designs': int(r.rejected_designs or 0),
            'avg_delivery_days': round(float(r.avg_delivery_days or 0), 1),
        })

    return processed_rows, pagination, level


@dashboard_bp.route('/design-variant-supplier-mapping')
def design_variant_supplier_mapping():
    try:
        unread_count = Notification.query.filter_by(is_read=False).count()
        sync_time = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%I:%M %p")

        params = _extract_filter_params()
        page = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 50, type=int)

        filter_options = _build_filter_options()
        stats = _compute_stats(params)
        processed_rows, pagination, level = _fetch_rows(params, page, per_page)

        return render_template(
            'design_variant_supplier_mapping.html',
            unread_count=unread_count,
            sync_time=sync_time,
            stats=stats,
            rows=processed_rows,
            pagination=pagination,
            current_level=level,
            filter_options=filter_options,
        )
    except Exception as exc:
        logger.exception("Error in design_variant_supplier_mapping")
        return f"Error: {exc}", 500


@dashboard_bp.route('/partial/design-variant-supplier-mapping')
@jwt_required()
def get_design_variant_supplier_mapping_partial():
    try:
        params = _extract_filter_params()
        parent_level = request.args.get('parent_level', '').strip() or None
        parent_value = request.args.get('parent_value')
        grandparent_value = request.args.get('grandparent_value')

        page = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 50, type=int)
        is_child_rows = bool(parent_level)

        processed_rows, pagination, level = _fetch_rows(
            params,
            page,
            per_page,
            parent_level=parent_level,
            parent_value=parent_value,
            grandparent_value=grandparent_value,
        )
        stats = _compute_stats(params)

        return render_template(
            'partials/_design_variant_supplier_mapping_table.html',
            rows=processed_rows,
            pagination=pagination if not is_child_rows else None,
            current_level=level,
            is_child_rows=is_child_rows,
            parent_level=parent_level,
            parent_value=parent_value,
            stats=stats,
        )
    except Exception as exc:
        logger.exception("Error in get_design_variant_supplier_mapping_partial")
        return (
            '<div class="p-8 text-center text-red-500 font-bold">'
            f'Backend Error: {exc}</div>'
        ), 200


@dashboard_bp.route('/settings/sync-design-variant-supplier-mapping', methods=['POST'])
def settings_sync_design_variant_supplier_mapping():
    roles = {str(role).upper() for role in session.get('roles', [])}
    if not session.get('user_id') or not ({'ADMIN', 'DATA_SYNC_USER'} & roles):
        return {'status': 'error', 'message': 'Unauthorized: Admin or Data Sync role required'}, 401

    from app.utils.sync_manager import sync_design_variant_supplier_mapping_data

    result = sync_design_variant_supplier_mapping_data(session.get('user_id'))
    return jsonify(result), 200 if result.get('status') == 'success' else 500


@dashboard_bp.route('/api/design-variant-supplier-mapping/design-images')
@require_report_access('/design-variant-supplier-mapping')
def get_design_variant_supplier_mapping_images():
    level = request.args.get('scope_level', 'all')
    if level not in {'all', 'party', 'collection', 'section'}:
        return jsonify(message='Invalid design selection.'), 400
    page = max(1, request.args.get('page', 1, type=int))
    per_page = 24
    M = DesignVariantSupplierMappingSnapshot
    try:
        query = _apply_filters(db.session.query(M), _extract_filter_params())
        for scope, column in [('party', M.party), ('collection', M.collection), ('section', M.section)]:
            if level == 'all':
                break
            value = request.args.get(f'scope_{scope}')
            if value is None:
                return jsonify(message='Incomplete design selection.'), 400
            query = _apply_unknown_aware_filter(query, column, value)
            if scope == level:
                break
        # Match the report's distinct-design counts even when several mappings
        # or variants share a UID. Never send all designs to the browser at once.
        query = query.filter(M.design_uid.isnot(None), M.design_uid != '').with_entities(
            M.design_uid.label('design_uid'),
            func.min(M.design_no).label('design_no'),
            func.min(M.design_name).label('design_name'),
        ).group_by(M.design_uid).order_by(M.design_uid)
        pagination = query.paginate(page=page, per_page=per_page, error_out=False)
        uids = [row.design_uid for row in pagination.items]
        images = lookup_design_image_urls(uids, get_external_db_connection)
        response = jsonify(
            designs=[dict(design_uid=row.design_uid, design_no=row.design_no,
                          design_name=row.design_name, image_url=images.get(row.design_uid))
                     for row in pagination.items],
            page=page, per_page=per_page, total=pagination.total,
            has_prev=pagination.has_prev, has_next=pagination.has_next,
        )
        response.headers['Cache-Control'] = 'no-store'
        return response
    except Exception:
        logger.exception('Unable to load supplier mapping design images')
        return jsonify(message='Unable to load design images. Please try again.'), 503
