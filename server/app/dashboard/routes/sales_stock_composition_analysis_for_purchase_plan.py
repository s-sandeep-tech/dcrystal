from datetime import date, datetime
from zoneinfo import ZoneInfo
import json
import logging
from flask import current_app, jsonify, render_template, request, session
from flask_jwt_extended import jwt_required, get_jwt_identity
from contextlib import closing
from functools import wraps
from io import BytesIO
from flask import send_file
from app.models.auth import User
from app.utils.access_policy import effective_roles
from app.dashboard import dashboard_bp
from app.extensions import db
from app.models.snapshots import BranchAuthoritySnapshot
from app.models.core import Notification
from app.services.purchase_plan_cache import (
    cached_purchase_plan_data, cached_purchase_plan_value,
    measure_purchase_plan, normalized_selections,
)
from app.services.sales_stock_composition_analysis_for_purchase_plan import (
    HIERARCHY,
    FILTERS,
    SORT_KEYS,
    calculate_fy_factor,
    fetch_purchase_plan_composition_data,
    get_purchase_plan_options,
    latest_purchase_plan_date,
    purchase_plan_hierarchy,
)
from app.utils.decorators import require_report_access, require_role, require_perm

logger = logging.getLogger(__name__)

ROUTE_URL = '/sales-stock-composition-analysis-for-purchase-plan'


def get_selected_date():
    val = request.args.get('date', '').strip()
    return date.fromisoformat(val) if val else None


def get_selected_sort():
    key = request.args.get('sort_by', 'label')
    order = request.args.get('sort_order', 'asc')
    return (key if key in SORT_KEYS else 'label', 'desc' if order == 'desc' else 'asc')


def get_selected_hierarchy_root():
    root = request.args.get('hierarchy_root')
    return root if root in HIERARCHY else HIERARCHY[0]


def business_head_branches(employee_code):
    from app.utils.sync_tasks import get_external_db_connection

    code = (employee_code or '').strip()
    if not code:
        return []
    with closing(get_external_db_connection()) as connection, connection.cursor() as cursor:
        cursor.execute("""
            SELECT DISTINCT branch_id
            FROM ext_view.vw_branch_hierarchy_purchase_bh_data
            WHERE business_head_emp_code::text = %s AND branch_id IS NOT NULL
        """, (code,))
        return sorted({int(row[0]) for row in cursor.fetchall()})


def get_authorized_branch_ids():
    """None means unrestricted. An empty list authorizes no branches."""
    user = db.session.get(User, int(get_jwt_identity()))
    roles = {role.upper() for role in effective_roles(user)}
    if roles.intersection({'ADMIN', 'MANAGER_2', 'MANAGER-BIC', 'TSK_DIRECTOR'}):
        return None
    if 'BUSINESS_HEAD' in roles:
        return business_head_branches(user.user_id)
    if 'SHOWROOM_MANAGER' in roles:
        try:
            code = int(user.user_id)
        except (ValueError, TypeError):
            return []
        records = BranchAuthoritySnapshot.query.filter_by(emp_code=code).all()
        return sorted({r.branch_id for r in records if r.branch_id is not None})
    return None


def with_branch_scope(view):
    @wraps(view)
    def scoped():
        try:
            ids = get_authorized_branch_ids()
        except Exception:
            logger.exception('Unable to resolve purchase plan branch access')
            db.session.rollback()
            return jsonify(error='Branch access is temporarily unavailable'), 503
        return view(authorized_branch_ids=ids)
    return scoped


@dashboard_bp.route('/api/sales-stock-composition-analysis-for-purchase-plan/contributors')
@jwt_required()
@require_report_access(ROUTE_URL)
@measure_purchase_plan('contributors')
@with_branch_scope
def sales_stock_composition_analysis_for_purchase_plan_contributors(authorized_branch_ids):
    try:
        path = json.loads(request.args.get('path', '[]'))
        root = get_selected_hierarchy_root()
        if not isinstance(path, list) or len(path) > len(purchase_plan_hierarchy(root)) or not all(isinstance(v, str) for v in path):
            return jsonify(error='Invalid hierarchy path'), 400
        selections = {k: request.args.getlist(k) for k in FILTERS if request.args.getlist(k)}
        selected_date = get_selected_date()
        data = cached_purchase_plan_value(
            'contributors', [selected_date.isoformat() if selected_date else None,
                             normalized_selections(selections), path, root, authorized_branch_ids],
            lambda: fetch_purchase_plan_composition_data(
                selected_date, selections, path, contributors=True, hierarchy_root=root,
                authorized_branch_ids=authorized_branch_ids))
        return jsonify(data)
    except (ValueError, TypeError):
        return jsonify(error='Invalid chart filters'), 400
    except Exception:
        db.session.rollback()
        logger.exception('Unable to load sales contributors')
        return jsonify(error='Unable to load sales contributors'), 500


@dashboard_bp.route(ROUTE_URL)
@require_report_access(ROUTE_URL)
@measure_purchase_plan('page')
@with_branch_scope
def sales_stock_composition_analysis_for_purchase_plan_page(authorized_branch_ids):
    try:
        unread_count = Notification.query.filter_by(is_read=False).count()
        snapshot_date = latest_purchase_plan_date(authorized_branch_ids)
        sync_time = snapshot_date.strftime("%d, %I:%M %p") if snapshot_date else datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%I:%M %p")
        permissions = session.get('permissions', [])

        factor, fy_days, elapsed_days, fy_label = calculate_fy_factor(snapshot_date or date.today())
        filter_options = cached_purchase_plan_value(
            'options', [authorized_branch_ids],
            lambda: get_purchase_plan_options(authorized_branch_ids=authorized_branch_ids))

        return render_template(
            'sales_stock_composition_analysis_for_purchase_plan.html',
            unread_count=unread_count,
            sync_time=sync_time,
            permissions=permissions,
            factor=factor,
            fy_label=fy_label,
            filter_options=filter_options,
            stats={},
            rows=[],
            total=None
        )
    except Exception as e:
        logger.exception("Error rendering sales_stock_composition_analysis_for_purchase_plan page: %s", str(e))
        db.session.rollback()
        return render_template(
            'sales_stock_composition_analysis_for_purchase_plan.html',
            unread_count=0,
            sync_time="LIVE",
            permissions=session.get('permissions', []),
            factor=1.0,
            fy_label="FY",
            filter_options={'dates': [], 'locations': [], 'divisions': ['Gold'], 'sections': [], 'classifications': [], 'makes': [], 'purities': []},
            stats={},
            rows=[],
            total=None
        )


@dashboard_bp.route('/partial/sales-stock-composition-analysis-for-purchase-plan')
@jwt_required()
@require_report_access(ROUTE_URL)
@measure_purchase_plan('main')
@with_branch_scope
def get_sales_stock_composition_analysis_for_purchase_plan_partial(authorized_branch_ids):
    try:
        selections = {}
        for k in FILTERS:
            vals = request.args.getlist(k)
            if not vals and request.args.get(k):
                vals = [v.strip() for v in request.args.get(k).split(',') if v.strip()]
            if vals:
                selections[k] = vals

        path_str = request.args.get('path', '[]')
        path = json.loads(path_str) if path_str else []

        sort_by, sort_order = get_selected_sort()
        hierarchy_root = get_selected_hierarchy_root()
        selected_date = get_selected_date()
        data = cached_purchase_plan_data(
            selected_date, selections, path, sort_by, sort_order, hierarchy_root,
            lambda: fetch_purchase_plan_composition_data(
                selected_date, selections, path=path, sort_by=sort_by,
                sort_order=sort_order, hierarchy_root=hierarchy_root, cache_shared=True,
                authorized_branch_ids=authorized_branch_ids),
            authorized_branch_ids=authorized_branch_ids,
        )

        return render_template(
            'partials/_view_sales_stock_composition_analysis_for_purchase_plan.html',
            rows=data.get('rows', []),
            total=data.get('total'),
            stats=data.get('stats', {}),
            level=data.get('level', 'section'),
            can_expand=data.get('can_expand', True),
            factor=data.get('factor', 1.0),
            fy_label=data.get('fy_label', 'FY'),
            path=path,
            search=request.args.get('search', ''),
            sort_by=sort_by,
            sort_order=sort_order,
            hierarchy=HIERARCHY,
            hierarchy_root=hierarchy_root,
        )
    except Exception as e:
        logger.exception("Error in sales_stock_composition_analysis_for_purchase_plan partial: %s", str(e))
        db.session.rollback()
        return render_template(
            'partials/_view_sales_stock_composition_analysis_for_purchase_plan.html',
            error_message=str(e),
            rows=[],
            total=None,
            stats={}
        )


@dashboard_bp.route('/partial/sales-stock-composition-analysis-for-purchase-plan/branch')
@jwt_required()
@require_report_access(ROUTE_URL)
@measure_purchase_plan('branch')
@with_branch_scope
def get_sales_stock_composition_analysis_for_purchase_plan_branch(authorized_branch_ids):
    try:
        path_str = request.args.get('path', '[]')
        path = json.loads(path_str) if path_str else []

        selections = {}
        for k in FILTERS:
            vals = request.args.getlist(k)
            if not vals and request.args.get(k):
                vals = [v.strip() for v in request.args.get(k).split(',') if v.strip()]
            if vals:
                selections[k] = vals

        sort_by, sort_order = get_selected_sort()
        selected_date = get_selected_date()
        hierarchy_root = get_selected_hierarchy_root()
        data = cached_purchase_plan_value(
            'branch', [selected_date.isoformat() if selected_date else None,
                       normalized_selections(selections), path, sort_by, sort_order, hierarchy_root,
                       authorized_branch_ids],
            lambda: fetch_purchase_plan_composition_data(
                selected_date, selections, path=path, sort_by=sort_by,
                sort_order=sort_order, hierarchy_root=hierarchy_root, cache_shared=True,
                authorized_branch_ids=authorized_branch_ids))

        return render_template(
            'partials/_view_sales_stock_composition_analysis_for_purchase_plan_branch.html',
            rows=data.get('rows', []),
            parent_path=path,
            can_expand=data.get('can_expand', False),
            level=data.get('level')
        )
    except Exception as e:
        logger.exception("Error in sales_stock_composition_analysis_for_purchase_plan branch: %s", str(e))
        db.session.rollback()
        return f'<tr><td colspan="7" class="p-2 text-center text-red-500 text-xs">Error: {str(e)}</td></tr>', 200


@dashboard_bp.route('/api/sales-stock-composition-analysis-for-purchase-plan/options')
@jwt_required()
@require_report_access(ROUTE_URL)
@measure_purchase_plan('options')
@with_branch_scope
def sales_stock_composition_analysis_for_purchase_plan_options(authorized_branch_ids):
    try:
        return jsonify(cached_purchase_plan_value(
            'options', [authorized_branch_ids],
            lambda: get_purchase_plan_options(authorized_branch_ids=authorized_branch_ids)))
    except Exception as e:
        logger.exception("Error fetching sales_stock_composition_analysis_for_purchase_plan options: %s", str(e))
        db.session.rollback()
        return jsonify({'dates': [], 'locations': [], 'sections': [], 'classifications': []})


@dashboard_bp.route('/api/sync/sales-stock-composition-analysis-for-purchase-plan', methods=['POST'])
@require_role(['ADMIN', 'DATA_SYNC_USER'])
def trigger_sync_sales_stock_composition_analysis_for_purchase_plan():
    from app.utils.sync_manager import sync_sales_stock_composition_analysis_data
    user = db.session.get(User, int(get_jwt_identity()))
    return jsonify(sync_sales_stock_composition_analysis_data(user.user_id))


@dashboard_bp.route('/api/sales-stock-composition-analysis-for-purchase-plan/export', methods=['POST'])
@jwt_required()
@require_report_access(ROUTE_URL)
@require_perm('report.export')
@with_branch_scope
def export_sales_stock_composition_analysis_for_purchase_plan(authorized_branch_ids):
    from openpyxl import Workbook

    filters = (request.get_json() or {}).get('filters', {})
    try:
        cutoff = date.fromisoformat(filters['date']) if filters.get('date') else None
    except (ValueError, TypeError):
        return jsonify(message='Invalid date'), 400
    selections = {key: filters[key] for key in FILTERS if filters.get(key)}
    if any(not isinstance(values, list) for values in selections.values()):
        return jsonify(message='Expected filter arrays'), 400
    root = filters.get('hierarchy_root')
    data = fetch_purchase_plan_composition_data(
        cutoff, selections, authorized_branch_ids=authorized_branch_ids,
        hierarchy_root=root if root in HIERARCHY else HIERARCHY[0],
        sort_by=filters.get('sort_by', 'label'), sort_order=filters.get('sort_order', 'asc'))
    book = Workbook()
    sheet = book.active
    sheet.title = 'Purchase Plan'
    columns = ('label', 'sales_weight', 'sales_pieces', 'provision_weight', 'provision_qty',
               'sales_composition', 'stock_composition', 'weight_turn', 'inshop_weight',
               'shop_weight_turn')
    sheet.append([key.replace('_', ' ').title() for key in columns])
    for row in data['rows']:
        sheet.append([row.get(key) for key in columns])
        sheet.cell(sheet.max_row, 1).data_type = 's'
    sheet.append(['Total'] + [data['total'].get(key) for key in columns[1:]])
    output = BytesIO()
    book.save(output)
    output.seek(0)
    return send_file(output, as_attachment=True, download_name='purchase-plan.xlsx')
