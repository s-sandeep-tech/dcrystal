"""Service for Sales & Stock Composition Analysis for Purchase Plan.

Reuses only the existing data model (SalesStockCompositionAnalysisSnapshot).
All calculations, hierarchy logic, and sorting are implemented independently.
"""

from datetime import date
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple
from sqlalchemy import String, case, cast, func, or_

from app.extensions import db
from app.models.sales_stock_composition_analysis import SalesStockCompositionAnalysisSnapshot as Snapshot

HIERARCHY: List[str] = [
    'section',
    'classification',
    'make',
    'collection',
    'wide_range',
    'weight',
    'purity',
]


def purchase_plan_hierarchy(root='section'):
    if root not in HIERARCHY:
        root = HIERARCHY[0]
    return HIERARCHY[HIERARCHY.index(root):]

BRANCH_FILTERS = {
    'location_group': 'location_groups',
    'branch_type': 'branch_types',
    'branch_status': 'branch_statuses',
}

FILTERS: List[str] = [
    'branch_id',
    *BRANCH_FILTERS,
    'division',
    'section',
    'classification',
    'make',
    'wide_range',
    'collection',
    'master_collection',
    'purity',
]

SORT_KEYS: Tuple[str, ...] = ('label', 'sales_composition', 'stock_composition', 'weight_turn', 'shop_weight_turn')


def dimension_expr(name: str):
    """Return SQL expression for a hierarchy dimension column."""
    if name == 'design_no':
        name = 'barcode'
    col = getattr(Snapshot, name)
    return func.coalesce(func.nullif(func.trim(cast(col, String)), ''), '(Unspecified)')


def calculate_fy_factor(cutoff_date: Optional[date]) -> Tuple[float, int, int, str]:
    """Calculate annualisation factor based on Indian financial year (April 1 - March 31).

    Factor = 365 / Elapsed inclusive FY days (fixed 365-day annualisation).
    """
    if not cutoff_date:
        return 1.0, 365, 365, "FY"

    if cutoff_date.month >= 4:
        fy_start = date(cutoff_date.year, 4, 1)
        fy_end = date(cutoff_date.year + 1, 3, 31)
    else:
        fy_start = date(cutoff_date.year - 1, 4, 1)
        fy_end = date(cutoff_date.year, 3, 31)

    inclusive_fy_days = (fy_end - fy_start).days + 1
    inclusive_elapsed_days = max(1, (cutoff_date - fy_start).days + 1)
    factor = 365.0 / float(inclusive_elapsed_days)
    fy_label = f"FY {fy_start.year}-{str(fy_end.year)[-2:]}"
    return factor, inclusive_fy_days, inclusive_elapsed_days, fy_label


def compute_ratio(numerator: Optional[float], denominator: Optional[float]) -> Optional[float]:
    """Calculate percentage ratio safely."""
    try:
        if numerator is not None and denominator is not None and Decimal(str(denominator)) != 0:
            return float(Decimal(str(numerator)) / Decimal(str(denominator)) * 100)
    except Exception:
        pass
    return None


def compute_turn_ratio(annualised_sales: Optional[float], provision: Optional[float]) -> Optional[float]:
    """Calculate stock turn ratio safely."""
    try:
        if annualised_sales is not None and provision is not None and Decimal(str(provision)) != 0:
            return float(Decimal(str(annualised_sales)) / Decimal(str(provision)))
    except Exception:
        pass
    return None


def sort_purchase_plan_rows(rows: List[Dict[str, Any]], sort_by: str = 'label', sort_order: str = 'asc') -> List[Dict[str, Any]]:
    """Sort rows by chosen column, keeping None values at the bottom."""
    key = sort_by if sort_by in SORT_KEYS else 'label'
    is_desc = (sort_order == 'desc')

    alphabetical = sorted(
        rows,
        key=lambda r: (str(r.get('label') or '').casefold(), str(r.get('label') or ''))
    )

    if key == 'label':
        return list(reversed(alphabetical)) if is_desc else alphabetical

    with_val = [r for r in alphabetical if r.get(key) is not None]
    without_val = [r for r in alphabetical if r.get(key) is None]

    return sorted(with_val, key=lambda r: r[key], reverse=is_desc) + without_val


def _apply_branch_scope(query, column, selected_vals, authorized_branch_ids):
    """Restrict a query to selected and/or role-authorized branch IDs."""
    selected_ids = [int(v) for v in (selected_vals or []) if str(v).isdigit()]
    if authorized_branch_ids is not None:
        allowed_set = set(authorized_branch_ids)
        effective_ids = [b for b in selected_ids if b in allowed_set] if selected_vals else list(authorized_branch_ids)
        if not effective_ids:
            return query.filter(False)
        return query.filter(column.in_(effective_ids))
    if selected_ids:
        return query.filter(column.in_(selected_ids))
    return query


def latest_purchase_plan_date(authorized_branch_ids):
    return _apply_branch_scope(
        db.session.query(func.max(Snapshot.date)), Snapshot.branch_id, None, authorized_branch_ids
    ).scalar()


def get_purchase_plan_options(authorized_branch_ids: Optional[List[int]] = None) -> Dict[str, Any]:
    """Fetch filter dropdown options directly from snapshot table."""
    base_q = _apply_branch_scope(db.session.query(Snapshot), Snapshot.branch_id, None, authorized_branch_ids)

    locations = [
        {'value': str(r[0]), 'label': r[1] or str(r[0])}
        for r in base_q.with_entities(Snapshot.branch_id, func.max(Snapshot.location_name))
        .filter(Snapshot.branch_id.isnot(None))
        .group_by(Snapshot.branch_id)
        .order_by(func.max(Snapshot.location_name))
    ]

    divisions = [
        r[0] for r in base_q.with_entities(dimension_expr('division'))
        .distinct().order_by(dimension_expr('division')) if r[0] and r[0] != '(Unspecified)'
    ]

    sections = [
        r[0] for r in base_q.with_entities(dimension_expr('section'))
        .distinct().order_by(dimension_expr('section')) if r[0] and r[0] != '(Unspecified)'
    ]

    classifications = [
        r[0] for r in base_q.with_entities(dimension_expr('classification'))
        .distinct().order_by(dimension_expr('classification')) if r[0] and r[0] != '(Unspecified)'
    ]

    makes = [
        r[0] for r in base_q.with_entities(dimension_expr('make'))
        .distinct().order_by(dimension_expr('make')) if r[0] and r[0] != '(Unspecified)'
    ]

    purities = [
        r[0] for r in base_q.with_entities(dimension_expr('purity'))
        .distinct().order_by(dimension_expr('purity')) if r[0] and r[0] != '(Unspecified)'
    ]

    dates = [
        r[0].isoformat() for r in base_q.with_entities(Snapshot.date)
        .filter(Snapshot.date.isnot(None)).distinct().order_by(Snapshot.date.desc())
    ]

    return {
        'dates': dates,
        'locations': locations,
        **{option_key: [
            r[0] for r in base_q.with_entities(dimension_expr(name))
            .distinct().order_by(dimension_expr(name))
        ] for name, option_key in BRANCH_FILTERS.items()},
        'divisions': divisions,
        'sections': sections,
        'classifications': classifications,
        'makes': makes,
        'purities': purities,
    }


def _group_stock_turns(cutoff, selections, authorized_ids, hierarchy, path, level):
    """Resolve membership before filtering products. Stock rows may lack branch metadata."""
    branch = Snapshot.branch_id
    base = _apply_branch_scope(db.session.query(Snapshot), branch, None, authorized_ids)
    if cutoff:
        base = base.filter(or_(Snapshot.date <= cutoff, Snapshot.date.is_(None)))

    metadata = [dimension_expr(k) for k in BRANCH_FILTERS]
    records = base.with_entities(
        branch, *metadata, func.min(Snapshot.min_trans_date), func.max(Snapshot.date)
    ).group_by(branch, *metadata)
    selected_ids = {int(v) for v in selections.get('branch_id', []) if str(v).isdigit()}
    selected = set()
    groups, statuses, starts, ends = {}, {}, {}, {}
    for bid, group, kind, status, first, last in records:
        if bid is None:
            continue
        if group != '(Unspecified)':
            groups.setdefault(bid, set()).add(group.upper())
        if status != '(Unspecified)':
            statuses.setdefault(bid, set()).add(status.upper())
        if first:
            starts[bid] = min(starts.get(bid, first), first)
        if last:
            ends[bid] = max(ends.get(bid, last), last)
        if selected_ids and bid not in selected_ids:
            continue
        if all(not selections.get(k) or value in selections[k]
               for k, value in zip(BRANCH_FILTERS, (group, kind, status))):
            selected.add(bid)

    # Never merge unrelated branches with missing or ambiguous group names.
    def group_key(bid):
        names = groups.get(bid, set())
        return next(iter(names)) if len(names) == 1 else bid

    wanted = {group_key(b) for b in selected}
    members = {b for b in groups.keys() | selected if group_key(b) in wanted}
    if not members:
        return (None, None), {}, 0.0, 0.0

    periods = {}
    for bid in members:
        key = group_key(bid)
        first, last = periods.get(key, (None, None))
        if bid in starts:
            first = min(first or starts[bid], starts[bid])
        if bid in ends:
            last = max(last or ends[bid], ends[bid])
        periods[key] = first, last

    factors = {}
    for key, (first, last) in periods.items():
        if last:
            fy_start = date(last.year - (last.month < 4), 4, 1)
            start = first if first and fy_start < first <= last else fy_start
            factors[key] = 365 / ((last - start).days + 1)

    query = base.filter(branch.in_(members))
    for name in FILTERS:
        if name == 'branch_id' or name in BRANCH_FILTERS or not selections.get(name):
            continue
        expr, values = dimension_expr(name), selections[name]
        if name == 'division':
            expr, values = func.upper(expr), [v.upper() for v in values]
        query = query.filter(expr.in_(values))

    # Keep off-path rows in the grand total without creating visible hierarchy rows.
    label = dimension_expr(level)
    for name, value in zip(hierarchy, path):
        label = case((dimension_expr(name) == value, label))
    sales = Snapshot.gross_weight
    if cutoff:
        sales = case((Snapshot.date <= cutoff, sales), else_=0)
    amounts = query.with_entities(
        branch, label, func.sum(sales), func.sum(Snapshot.provision_weight),
        func.sum(Snapshot.inshop_weight), func.count() - func.count(Snapshot.inshop_weight)
    ).group_by(branch, label)
    totals = {}
    for bid, item, weight, provision, shop, missing_shop in amounts:
        key = group_key(bid)
        active = 'ACTIVE' in statuses.get(bid, ())
        for bucket in ([None, item] if item is not None else [None]):
            annual, stock, shop_total = totals.get(bucket, (0, 0, 0))
            if weight:
                annual = (annual + float(weight) * factors[key]
                          if annual is not None and key in factors else None)
            if active:
                stock += float(provision or 0)
                if missing_shop:
                    shop_total = None
                elif shop_total is not None:
                    shop_total += float(shop or 0)
            totals[bucket] = annual, stock, shop_total
    turns = {
        k: (compute_turn_ratio(annual, stock), compute_turn_ratio(annual, shop))
        for k, (annual, stock, shop) in totals.items()
    }
    _, active_provision, active_shop = totals.get(None, (0.0, 0.0, 0.0))
    return turns.pop(None, (None, None)), turns, active_provision, active_shop


def fetch_purchase_plan_composition_data(
    source_date: Optional[date],
    selections: Dict[str, List[str]],
    path: Optional[List[str]] = None,
    contributors: bool = False,
    sort_by: str = 'label',
    sort_order: str = 'asc',
    hierarchy_root: str = 'section',
    cache_shared: bool = False,
    authorized_branch_ids: Optional[List[int]] = None,
) -> Dict[str, Any]:
    """Calculate Sales & Stock Composition Analysis specifically for Purchase Plan.

    Includes only:
    - Product Hierarchy
    - Sales Composition %
    - Stock Composition %
    - Stock Turn in Weight %
    """
    if path is None:
        path = []
    hierarchy = purchase_plan_hierarchy(hierarchy_root)

    selected_date = source_date
    effective_date = selected_date or latest_purchase_plan_date(authorized_branch_ids)
    factor, inclusive_fy_days, inclusive_elapsed_days, fy_label = calculate_fy_factor(effective_date)

    # Base sales query
    sales_q = db.session.query(Snapshot)
    if selected_date:
        sales_q = sales_q.filter(Snapshot.date <= selected_date)

    sales_q = _apply_branch_scope(sales_q, Snapshot.branch_id, selections.get('branch_id'), authorized_branch_ids)
    for name in FILTERS:
        if name == 'branch_id':
            continue
        vals = selections.get(name)
        if vals:
            if name == 'division':
                upper_vals = [v.upper() for v in vals]
                sales_q = sales_q.filter(func.upper(dimension_expr('division')).in_(upper_vals))
            else:
                sales_q = sales_q.filter(dimension_expr(name).in_(vals))

    # Top contributors for modal pie chart
    if contributors:
        for name, value in zip(hierarchy, path):
            sales_q = sales_q.filter(dimension_expr(name) == value)

        depth = len(path)
        level_name = hierarchy[depth] if depth < len(hierarchy) else 'design_no'
        level_expr = dimension_expr(level_name)
        weight_sum = func.sum(func.coalesce(Snapshot.gross_weight, 0))

        grouped = sales_q.with_entities(level_expr.label('lbl'), weight_sum.label('wt')).group_by(level_expr).subquery()
        pos_total, neg_total = db.session.query(
            func.sum(case((grouped.c.wt > 0, grouped.c.wt), else_=0)),
            func.sum(case((grouped.c.wt < 0, grouped.c.wt), else_=0))
        ).one()

        top_rows = db.session.query(grouped).filter(grouped.c.wt > 0).order_by(
            grouped.c.wt.desc(), grouped.c.lbl
        ).limit(10).all()

        items = [{'label': r.lbl, 'weight': float(r.wt)} for r in top_rows]
        others = float(pos_total or 0) - sum(i['weight'] for i in items)
        if others > 0.000001:
            items.append({'label': 'Others', 'weight': others})

        # Query stock contributors
        stock_c_q = db.session.query(Snapshot)
        if selected_date:
            stock_c_q = stock_c_q.filter(or_(Snapshot.date <= selected_date, Snapshot.date.is_(None)))
        stock_c_q = _apply_branch_scope(stock_c_q, Snapshot.branch_id, selections.get('branch_id'), authorized_branch_ids)
        for name in FILTERS:
            if name == 'branch_id':
                continue
            vals = selections.get(name)
            if vals:
                if name == 'division':
                    upper_vals = [v.upper() for v in vals]
                    stock_c_q = stock_c_q.filter(func.upper(dimension_expr('division')).in_(upper_vals))
                else:
                    stock_c_q = stock_c_q.filter(dimension_expr(name).in_(vals))

        for name, value in zip(hierarchy, path):
            stock_c_q = stock_c_q.filter(dimension_expr(name) == value)

        stock_weight_sum = func.sum(func.coalesce(Snapshot.provision_weight, 0))
        stock_grouped = stock_c_q.with_entities(level_expr.label('lbl'), stock_weight_sum.label('wt')).group_by(level_expr).subquery()
        stock_pos_total, stock_neg_total = db.session.query(
            func.sum(case((stock_grouped.c.wt > 0, stock_grouped.c.wt), else_=0)),
            func.sum(case((stock_grouped.c.wt < 0, stock_grouped.c.wt), else_=0))
        ).one()

        stock_top_rows = db.session.query(stock_grouped).filter(stock_grouped.c.wt > 0).order_by(
            stock_grouped.c.wt.desc(), stock_grouped.c.lbl
        ).limit(10).all()

        stock_items = [{'label': r.lbl, 'weight': float(r.wt)} for r in stock_top_rows]
        stock_others = float(stock_pos_total or 0) - sum(i['weight'] for i in stock_items)
        if stock_others > 0.000001:
            stock_items.append({'label': 'Others', 'weight': stock_others})

        return {
            'level': level_name,
            'cutoff': effective_date.isoformat() if effective_date else None,
            'items': items,
            'negative_weight': float(neg_total or 0),
            'net_weight': float(pos_total or 0) + float(neg_total or 0),
            'sales': {
                'items': items,
                'negative_weight': float(neg_total or 0),
                'net_weight': float(pos_total or 0) + float(neg_total or 0),
                'total_positive_weight': float(pos_total or 0),
            },
            'stock': {
                'items': stock_items,
                'negative_weight': float(stock_neg_total or 0),
                'net_weight': float(stock_pos_total or 0) + float(stock_neg_total or 0),
                'total_positive_weight': float(stock_pos_total or 0),
            }
        }

    # Resolve location dates and factors
    location_key_expr = case(
        (Snapshot.branch_id.isnot(None), 'branch:' + cast(Snapshot.branch_id, String)),
        else_='location:' + dimension_expr('location_name')
    )

    def build_location_factors():
        location_dates_q = db.session.query(
            location_key_expr,
            func.max(Snapshot.date),
            func.min(Snapshot.min_trans_date)
        ).group_by(location_key_expr)

        if selected_date:
            location_dates_q = location_dates_q.filter(Snapshot.date <= selected_date)

        location_dates_q = _apply_branch_scope(
            location_dates_q, Snapshot.branch_id, selections.get('branch_id'), authorized_branch_ids)

        for name in BRANCH_FILTERS:
            if selections.get(name):
                location_dates_q = location_dates_q.filter(dimension_expr(name).in_(selections[name]))

        location_factors: List[Dict[str, Any]] = []
        factors_by_loc: Dict[str, float] = {}
        projected_locations = set()

        for loc_key, loc_date, first_sales_date in location_dates_q.all():
            if loc_date is None:
                continue
            loc_fac, l_days, l_elapsed, l_label = calculate_fy_factor(loc_date)
            loc_fy_start = date(loc_date.year if loc_date.month >= 4 else loc_date.year - 1, 4, 1)
            projected_days = 365
            if first_sales_date and loc_fy_start < first_sales_date <= loc_date:
                projected_locations.add(loc_key)
                l_elapsed = (loc_date - first_sales_date).days + 1
                loc_fac = projected_days / l_elapsed

            factors_by_loc[loc_key] = loc_fac
            location_factors.append({
                'location_key': loc_key,
                'date': loc_date.isoformat(),
                'first_sales_date': first_sales_date.isoformat() if first_sales_date else None,
                'includes_projection': loc_key in projected_locations,
                'factor': loc_fac,
                'fy_label': l_label,
                'inclusive_fy_days': l_days,
                'projected_days': projected_days,
                'inclusive_elapsed_days': l_elapsed
            })

        return {
            "location_factors": location_factors,
            "factors_by_loc": factors_by_loc,
            "projected_locations": sorted(projected_locations),
        }

    if cache_shared:
        from app.services.purchase_plan_cache import cached_purchase_plan_value, normalized_selections
        factor_filters = {k: v for k, v in selections.items()
                          if k in ('branch_id', *BRANCH_FILTERS)}
        factor_data = cached_purchase_plan_value(
            'factors', [selected_date.isoformat() if selected_date else None,
                        normalized_selections(factor_filters), authorized_branch_ids], build_location_factors)
    else:
        factor_data = build_location_factors()
    location_factors = factor_data['location_factors']
    factors_by_loc = factor_data['factors_by_loc']
    projected_locations = set(factor_data['projected_locations'])

    def aggregate_sales_weights(query, group_dim=None):
        keys = [location_key_expr] if group_dim is None else [group_dim, location_key_expr]
        results = query.with_entities(
            *keys,
            func.sum(func.coalesce(Snapshot.gross_weight, 0)),
            func.sum(Snapshot.pieces),
            func.count() - func.count(Snapshot.pieces),
        ).group_by(*keys).all()

        aggregates: Dict[Any, List[float]] = {}
        for res in results:
            grp_lbl = None if group_dim is None else res[0]
            loc_k, wt, pieces, missing_pieces = res[-4:]
            # [sales_weight, adjusted_sales_weight, missing_factor_count,
            #  projected_location_count, pieces, missing_pieces_count]
            t = aggregates.setdefault(grp_lbl, [0.0] * 6)
            t[4] += float(pieces or 0)
            t[5] += missing_pieces
            if loc_k in projected_locations:
                t[3] += 1
            f = factors_by_loc.get(loc_k)
            t[0] += float(wt or 0)
            if f is None:
                t[2] += 1
            else:
                t[1] += float(wt or 0) * f
        return aggregates

    # Stock query
    filter_dims = {
        k: dimension_expr(k).label(k)
        for k in (HIERARCHY + [f for f in FILTERS if f not in HIERARCHY and f != 'branch_id'])
    }
    dims = list(filter_dims.values())
    prov_expr = func.coalesce(Snapshot.provision_weight, 0)
    stock_subq = db.session.query(
        Snapshot.branch_id.label('branch_id'),
        Snapshot.date.label('date'),
        *dims,
        prov_expr.label('provision'),
        Snapshot.provision_qty.label('provision_qty'),
        Snapshot.inshop_weight.label('inshop_weight')
    ).subquery()

    stock_q = db.session.query(stock_subq)
    if selected_date:
        stock_q = stock_q.filter(or_(stock_subq.c.date <= selected_date, stock_subq.c.date.is_(None)))

    stock_q = _apply_branch_scope(stock_q, stock_subq.c.branch_id, selections.get('branch_id'), authorized_branch_ids)
    for name in FILTERS:
        if name == 'branch_id':
            continue
        vals = selections.get(name)
        if vals:
            if name == 'division':
                upper_vals = [v.upper() for v in vals]
                stock_q = stock_q.filter(func.upper(cast(getattr(stock_subq.c, 'division'), String)).in_(upper_vals))
            else:
                stock_q = stock_q.filter(cast(getattr(stock_subq.c, name), String).in_(vals))

    # Overall totals are independent of the expanded path/hierarchy/sort.
    def build_overall_totals():
        sales = aggregate_sales_weights(sales_q).get(None, [0.0] * 6)
        provision, quantity, shop, missing = stock_q.with_entities(
            func.sum(stock_subq.c.provision),
            func.sum(stock_subq.c.provision_qty),
            func.sum(stock_subq.c.inshop_weight),
            func.count() - func.count(stock_subq.c.inshop_weight),
        ).one()
        return {
            'sales': sales,
            'provision': float(provision or 0),
            'quantity': float(quantity or 0),
            'shop': None if missing else float(shop or 0),
        }

    if cache_shared:
        totals = cached_purchase_plan_value(
            'totals', [selected_date.isoformat() if selected_date else None,
                       normalized_selections(selections), authorized_branch_ids], build_overall_totals)
    else:
        totals = build_overall_totals()
    total_sales_agg = totals['sales']
    grand_sales_pieces = None if total_sales_agg[5] else total_sales_agg[4]
    grand_sales_weight = float(total_sales_agg[0] or 0)
    grand_includes_projection = bool(total_sales_agg[3])
    grand_stock_weight = totals['provision']
    grand_provision_qty = totals['quantity']
    grand_shop_weight = totals['shop']

    # Drilldown filtering
    for name, value in zip(hierarchy, path):
        sales_q = sales_q.filter(dimension_expr(name) == value)
        stock_q = stock_q.filter(getattr(stock_subq.c, name) == value)

    depth = len(path)
    cur_level = hierarchy[depth] if depth < len(hierarchy) else hierarchy[-1]
    can_expand = depth < (len(hierarchy) - 1)

    (grand_turn_weight, grand_shop_turn), group_turns, active_provision, active_shop = _group_stock_turns(
        selected_date, selections, authorized_branch_ids, hierarchy, path, cur_level)
    sales_group_map = aggregate_sales_weights(sales_q, dimension_expr(cur_level))

    stock_group_rows = stock_q.with_entities(
        getattr(stock_subq.c, cur_level),
        func.sum(stock_subq.c.provision),
        func.sum(stock_subq.c.inshop_weight),
        func.count() - func.count(stock_subq.c.inshop_weight),
        func.sum(stock_subq.c.provision_qty),
    ).group_by(getattr(stock_subq.c, cur_level)).all()

    combined_groups: Dict[str, Dict[str, Any]] = {}

    for lbl, totals in sales_group_map.items():
        clean_lbl = lbl or '(Unspecified)'
        ann_wt = None if totals[2] else totals[1]
        combined_groups[clean_lbl] = {
            'sales_weight': totals[0],
            'sales_pieces': None if totals[5] else totals[4],
            'annualised_sales_weight': ann_wt,
            'provision_weight': 0.0,
            'provision_qty': 0.0,
            'inshop_weight': 0.0,
            'includes_projection': bool(totals[3])
        }

    for row in stock_group_rows:
        lbl = row[0] or '(Unspecified)'
        pw = float(row[1] or 0)
        if lbl not in combined_groups:
            combined_groups[lbl] = {
                'sales_weight': 0.0,
                'sales_pieces': 0.0,
                'annualised_sales_weight': 0.0,
                'provision_weight': pw,
                'includes_projection': False
            }
        else:
            combined_groups[lbl]['provision_weight'] = pw
        combined_groups[lbl]['inshop_weight'] = None if row[3] else float(row[2] or 0)
        combined_groups[lbl]['provision_qty'] = float(row[4] or 0)

    rows: List[Dict[str, Any]] = []
    for lbl, data in combined_groups.items():
        sw = data['sales_weight']
        pw = data['provision_weight']

        s_comp = compute_ratio(sw, grand_sales_weight)
        st_comp = compute_ratio(pw, grand_stock_weight)
        w_turn, shop_turn = group_turns.get(lbl, (None, None))

        rows.append({
            'label': lbl,
            'sales_weight': sw,
            'sales_pieces': data['sales_pieces'],
            'provision_weight': pw,
            'provision_qty': data['provision_qty'],
            'sales_composition': s_comp,
            'stock_composition': st_comp,
            'weight_turn': w_turn,
            'inshop_weight': data['inshop_weight'],
            'shop_weight_turn': shop_turn,
            'includes_projection': data['includes_projection']
        })

    sorted_rows = sort_purchase_plan_rows(rows, sort_by=sort_by, sort_order=sort_order)

    factor_periods = {(i['date'], i['projected_days'], i['inclusive_elapsed_days']) for i in location_factors}
    effective_factor = location_factors[0]['factor'] if len(factor_periods) == 1 else None

    return {
        'rows': sorted_rows,
        'total': {
            'sales_weight': grand_sales_weight,
            'sales_pieces': grand_sales_pieces,
            'provision_weight': grand_stock_weight,
            'provision_qty': grand_provision_qty,
            'sales_composition': 100.0 if grand_sales_weight > 0 else 0.0,
            'stock_composition': 100.0 if grand_stock_weight > 0 else 0.0,
            'weight_turn': grand_turn_weight,
            'inshop_weight': grand_shop_weight,
            'shop_weight_turn': grand_shop_turn,
            'includes_projection': grand_includes_projection
        },
        'stats': {
            'sales_weight': grand_sales_weight,
            'provision_weight': active_provision,
            'inshop_weight': active_shop,
            'turn_weight': grand_turn_weight,
            'shop_weight_turn': grand_shop_turn,
            'includes_projection': grand_includes_projection,
            'factor': effective_factor,
            'cutoff_date': effective_date.isoformat() if effective_date else None,
            'fy_label': fy_label,
            'inclusive_fy_days': inclusive_fy_days,
            'inclusive_elapsed_days': inclusive_elapsed_days,
            'location_factors': location_factors,
            'missing_factor': any(f is None for f in factors_by_loc.values())
        },
        'level': cur_level,
        'can_expand': can_expand,
        'factor': effective_factor or 1.0,
        'fy_label': fy_label,
    }

