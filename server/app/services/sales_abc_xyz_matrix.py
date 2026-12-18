"""Classify product groups from monthly sales observations."""
from calendar import monthrange
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import os
from statistics import mean, pstdev

from app.services import sales_xyz_drilldown as sales

LEVELS = sales.HIERARCHIES['default'] + (sales.MAKE, sales.TYPE)
FILTERS = {key: value for key, value in sales.FILTERS.items() if key != 'trans_type'}
METRICS = {'pieces': 'Sold quantity', 'weight': 'Sold weight', 'turnover': 'Net turnover', 'profit': 'Profit / TSK'}


def defaults():
    return sales.defaults()


def parse(args):
    args = args.copy()
    start, end = defaults()
    args['start'] = start.isoformat()
    args['end'] = end.isoformat()
    args.setdefault('branch_type_set', '1')
    args.pop('trans_type', None)
    args.pop('trans_type_all', None)
    filters = sales.parse_filters(args)
    depth = int(args.get('depth', 3))
    basis = args.get('basis', 'pieces')
    scope = args.get('scope', 'overall')
    if not 1 <= depth <= len(LEVELS) or basis not in METRICS or scope not in ('overall', 'parent'):
        raise ValueError('Choose a valid grouping, ABC basis and ranking scope.')
    limits = tuple(Decimal(args.get(key, default)) for key, default in
                   zip(('a', 'b', 'x', 'y'), ('80', '95', '50', '100')))
    a, b, x, y = limits
    if not all(value.is_finite() for value in limits) or not (0 < a < b < 100 and 0 <= x < y):
        raise ValueError('Enter increasing ABC and XYZ thresholds.')
    filters['low'] = int(args.get('low', 30))
    filters['high'] = int(args.get('high', 90))
    if not 0 < filters['low'] < filters['high'] <= 3650:
        raise ValueError('Cover limits must increase from 1 to 3650 days.')
    return filters, depth, basis, scope, limits


def months_between(start, end):
    return [date(index // 12, index % 12 + 1, 1)
            for index in range(start.year * 12 + start.month - 1, end.year * 12 + end.month)]


def classify(records, months, observed, basis, scope, limits, *, partial=False):
    a, b, x, y = limits
    groups = {}
    for row in records:
        ids = tuple(row[f'id{i}'] for i in range(row['depth']))
        labels = [row[f'label{i}'] or 'Unspecified' for i in range(row['depth'])]
        group = groups.setdefault(ids, dict(ids=ids, labels=labels, series={}, **dict.fromkeys(METRICS, 0)))
        group['labels'] = min(group['labels'], labels)
        group['series'][row['month']] = row['pieces']
        for metric in METRICS:
            group[metric] += row[metric]

    buckets = defaultdict(list)
    for ids, group in groups.items():
        buckets[ids[:-1] if scope == 'parent' else ()].append((ids, group))

    positive_total = sum(max(0, group[basis]) for group in groups.values())
    result = []
    for bucket in buckets.values():
        total = sum(max(0, group[basis]) for _, group in bucket)
        running = 0
        for _, group in sorted(bucket, key=lambda entry: (-entry[1][basis], entry[1]['labels'], str(entry[0]))):
            value = group[basis]
            abc = None
            if value > 0:
                abc = 'A' if running * 100 < total * a else 'B' if running * 100 < total * b else 'C'
                running += value
            series = [group['series'].get(month, 0) if month in observed else None for month in months]
            active = sum(value is not None and value > 0 for value in series)
            history = series[:-1] if partial else series
            complete = len(history) >= 2 and all(value is not None and value >= 0 for value in history)
            average = mean(history) if complete else None
            deviation = pstdev(history) if complete else None
            cv = 100 * deviation / average if average else None
            xyz = ('X' if cv <= x else 'Y' if cv <= y else 'Z') if cv is not None else None
            del group['series']
            result.append(dict(group, abc=abc, xyz=xyz, cell=abc + xyz if abc and xyz else 'Unclassified',
                               monthly=series, active=active, average=average, deviation=deviation, cv=cv,
                               contribution=value * 100 / positive_total if positive_total and value > 0 else 0))
    return result


def matrix(cur, filters, depth, basis, scope, limits):
    levels = LEVELS[:depth]
    date_expr = 'COALESCE(trans_date::date, date)'
    month_expr = f"DATE_TRUNC('month', {date_expr})::date"
    required = {'trans_date', 'date', 'trans_type', 'pieces', 'net_weight', 'turn_over', 'tsk'}
    required.update(filters['exclusions'])
    required.update(filters['selections'])
    required.update(filters['all_selections'])
    required.update(filters['owner_visibility'].get('columns', ()))
    required.update(column for key, label, _ in levels for column in (key, label))
    sales.validate_columns(cur, required)

    geography = {'branch_id', 'branch_type', 'state_name', 'location_group'}
    coverage = dict(filters, exclusions={}, **{
        name: {key: value for key, value in filters[name].items() if key in geography}
        for name in ('selections', 'all_selections')
    })
    where, params = sales.where_clause(coverage)
    cur.execute(f"""SELECT {month_expr} AS month, COUNT(*) AS invoices,
                   COUNT(*) FILTER (WHERE pieces IS NULL OR pieces < 0) AS invalid_qty
                   FROM {sales.SOURCE} WHERE {where} AND trans_type = 'INVOICE' GROUP BY 1""", params)
    observations = {row['month']: dict(row) for row in cur.fetchall()}
    observed = {month for month, row in observations.items() if row['invalid_qty'] == 0}
    months = months_between(filters['start'], filters['end'])

    where, params = sales.where_clause(filters)
    ids = [f'"{key}"::text AS id{i}' for i, (key, _, _) in enumerate(levels)]
    labels = [f'MIN(NULLIF(BTRIM("{label}"::text), \'\')) AS label{i}'
              for i, (_, label, _) in enumerate(levels)]
    return_sign = os.getenv('SALES_PREDICTION_RETURN_SIGN', 'signed')
    if return_sign not in ('signed', 'positive'):
        raise sales.SourceDataError('Invalid sales return-sign configuration.')
    return_multiplier, invalid_sign = (-1, '<') if return_sign == 'positive' else (1, '>')
    grouping = ', '.join(str(index) for index in range(1, depth + 2))
    cur.execute(f"""SELECT {month_expr} AS month, {', '.join(ids + labels)},
        COALESCE(SUM(pieces::numeric) FILTER (WHERE trans_type = 'INVOICE'), 0) AS pieces,
        COALESCE(SUM(net_weight::numeric) FILTER (WHERE trans_type = 'INVOICE'), 0) / 1000 AS weight,
        COALESCE(SUM(turn_over::numeric * CASE WHEN trans_type = 'SR' THEN %s ELSE 1 END), 0) AS turnover,
        COALESCE(SUM(tsk::numeric), 0) AS profit,
        COUNT(*) FILTER (WHERE turn_over IS NULL OR
                         (trans_type = 'SR' AND turn_over {invalid_sign} 0)) AS invalid_turnover
        FROM {sales.SOURCE} WHERE {where} GROUP BY {grouping} LIMIT %s""",
                [return_multiplier, *params, sales.MAX_SIBLINGS * 12 + 1])
    records = cur.fetchall()
    if len(records) > sales.MAX_SIBLINGS * 12:
        raise sales.SourceDataError('Too many monthly groups. Narrow the filters or choose a higher grouping.')
    if any(row['invalid_turnover'] for row in records):
        raise sales.SourceDataError('Source turnover is missing or sales-return signs differ from configuration.')
    end = filters['end']
    partial = end.day < monthrange(end.year, end.month)[1]
    rows = classify((dict(row, depth=depth) for row in records), months, observed, basis, scope, limits,
                    partial=partial)
    if len(rows) > sales.MAX_SIBLINGS:
        raise sales.SourceDataError('Too many product groups. Narrow the filters or choose a higher grouping.')
    return dict(rows=rows, start=filters['start'].isoformat(), end=end.isoformat(), partial=partial, months=[month.isoformat()[:7] for month in months],
                coverage=[dict(month=month.isoformat()[:7], invoices=observations.get(month, {}).get('invoices', 0),
                               invalid_qty=observations.get(month, {}).get('invalid_qty', 0),
                               observed=month in observed) for month in months])


def product_key(ids):
    # Sales and inventory can use different decimal scales for the same range.
    values = list(ids)
    if len(values) >= 3 and values[2] is not None:
        try:
            values[2] = Decimal(values[2]).normalize()
        except InvalidOperation:
            pass  # Text bands can only match identical labels.
    return tuple(values)


VALUATION_DIMENSIONS = {
    'branch_id': 'location', 'section_id': 'section', 'purity_id': 'purity',
    'make_id': 'make', 'collection_id': 'collection',
}


def load_inventory(filters, depth, dimension=None, path=()):
    from sqlalchemy import text
    from app.extensions import db

    if filters['owner_visibility'].get('columns'):
        return [], 'The stock extract lacks owner employee IDs. Inventory is unavailable for this access scope.'
    fields = set(filters['selections']) | set(filters['all_selections'])
    if fields & {'location_group', 'invoice_type'}:
        return [], 'Clear Location Group and Invoice Type to compare sales with matching inventory.'
    conditions = []
    params = {}
    for name in ('selections', 'all_selections'):
        for field, values in filters[name].items():
            column = 'state' if field == 'state_name' else field
            expression = f'CAST("{column}" AS TEXT)'
            if field == 'range_weight':
                expression = '"range_weight"'
                values = [Decimal(value) for value in values]
            if name == 'all_selections':
                conditions.append(f'{expression} IS NOT NULL')
            if values:
                param = f'filter{len(params)}'
                operator = '= ANY' if name == 'selections' else '<> ALL'
                conditions.append(f'{expression} {operator} (:{param})')
                params[param] = values
    for field, values in filters['exclusions'].items():
        conditions.append(f"""UPPER(TRIM(COALESCE("{field}", ''))) <> ALL (:exclude_{field})""")
        params[f'exclude_{field}'] = values
    for i, (field, value) in enumerate(path):
        if field not in VALUATION_DIMENSIONS:
            raise ValueError('Invalid inventory dimension.')
        conditions.append(f'CAST("{field}" AS TEXT) IS NOT DISTINCT FROM :path{i}')
        params[f'path{i}'] = value
    if dimension:
        if dimension not in VALUATION_DIMENSIONS:
            raise ValueError('Invalid inventory dimension.')
        levels = [(dimension, VALUATION_DIMENSIONS[dimension], '')]
        depth = 1
    else:
        levels = LEVELS[:depth]
    ids = [f'CAST("{key}" AS TEXT) AS id{i}' for i, (key, _, _) in enumerate(levels)]
    labels = [f'MIN(NULLIF(TRIM(CAST("{label}" AS TEXT)), \'\')) AS label{i}'
              for i, (_, label, _) in enumerate(levels)]
    valued = 'in_shop_pcs > 0 AND in_shop_amt > 0'
    missing = 'in_shop_pcs > 0 AND COALESCE(in_shop_amt, 0) <= 0'
    measures = [
        f'COUNT(*) FILTER (WHERE {missing}) AS discrepancies',
        f'COUNT(*) FILTER (WHERE {valued}) AS valued_count',
        f'COALESCE(SUM(in_shop_amt) FILTER (WHERE {valued}), 0) AS recorded',
        f'COALESCE(SUM(in_shop_wt) FILTER (WHERE {valued}), 0) / 1000.0 AS valued_kg',
        f'COALESCE(SUM(in_shop_wt) FILTER (WHERE {missing}), 0) / 1000.0 AS missing_kg',
        f'COALESCE(SUM(in_shop_pcs) FILTER (WHERE {missing}), 0) AS missing_pcs',
    ]
    for column, alias in [('in_shop_pcs', 'stock'), ('in_shop_wt', 'stock_weight'),
                          ('prov_pieces', 'provision'), ('prov_gr_wt', 'provision_weight')]:
        scale = 1000 if column.endswith('wt') else 1
        measures.append(f"""CASE WHEN COUNT({column}) = COUNT(*) AND MIN({column}) >= 0
                         THEN SUM({column}) / {scale}.0 END AS {alias}""")
    grouping = ', '.join(str(i + 1) for i in range(depth))
    where = ' AND '.join(conditions) or 'TRUE'
    having = f'HAVING COUNT(*) FILTER (WHERE {missing}) > 0' if dimension else ''
    query = f"""SELECT {', '.join(ids + labels + measures)}, MIN(snapshot_date) AS oldest,
                       MAX(snapshot_date) AS newest
                FROM provision_stock_raw_snapshot WHERE {where}
                GROUP BY {grouping} {having} LIMIT {sales.MAX_SIBLINGS + 1}"""
    with db.engine.connect() as connection:
        connection.execute(text("SET LOCAL statement_timeout = '20s'"))
        records = connection.execute(text(query), params).mappings().all()
    if len(records) > sales.MAX_SIBLINGS:
        return [], 'Too many inventory groups. Narrow the filters or choose a higher grouping.'
    if dimension and not records:
        return [], 'No discrepancies found for this selection.'
    return records, '' if records else 'No matching inventory records.'


def valuation(record):
    if record is None or record['stock'] is None:
        return dict(valuation='Unavailable')
    result = {key: record[key] for key in ('discrepancies', 'recorded', 'valued_kg', 'missing_kg', 'missing_pcs')}
    if not record['stock']:
        status = 'No stock'
    elif not record['valued_count']:
        status = 'Unvalued'
        result['recorded'] = None
    elif record['discrepancies']:
        status = 'Partial'
    else:
        status = 'Complete'
    valued = record['valued_kg']
    weight = valued + record['missing_kg']
    if record['stock_weight'] is None:
        result.update(valued_kg=None, missing_kg=None)
        weight = 0
    result.update(valuation=status, coverage=100 * valued / weight if weight else None,
                  per_gram=record['recorded'] / (1000 * valued) if valued and weight else None)
    return result


def discrepancies(filters, args):
    dimension = args.get('field')
    path = [(field, args.get('by_' + field) or None)
            for field in VALUATION_DIMENSIONS if 'by_' + field in args]
    if dimension not in VALUATION_DIMENSIONS:
        raise ValueError('Choose a valuation dimension.')
    records, warning = load_inventory(filters, 1, dimension, path)
    rows = [dict(valuation(r), id=r['id0'], label=r['label0'] or 'Unspecified') for r in records]
    rows.sort(key=lambda row: row.get('missing_kg') or 0, reverse=True)
    oldest = min((r['oldest'] for r in records if r['oldest']), default=None)
    return dict(rows=rows, warning=warning, oldest=oldest.isoformat() if oldest else None)


def enrich_inventory(data, filters, depth):
    from sqlalchemy.exc import SQLAlchemyError
    from flask import current_app

    try:
        records, warning = load_inventory(filters, depth)
    except SQLAlchemyError:
        current_app.logger.exception('Matrix inventory query failed')
        records, warning = [], 'Inventory could not be loaded. Refresh to retry.'
    oldest = min((r['oldest'] for r in records if r['oldest']), default=None)
    newest = max((r['newest'] for r in records if r['newest']), default=None)
    if records and (not oldest or oldest.date() < sales.defaults()[1] - timedelta(days=1)):
        warning = 'Stock updates are older than one day or undated. Confirm freshness before replenishing.'
    index = {}
    for record in records:
        key = product_key([record[f'id{i}'] for i in range(depth)])
        if None not in key:
            index[key] = record
    days = (filters['end'] - filters['start']).days + 1
    end = filters['end']
    months = len(data['months']) - 1 + Decimal(end.day) / monthrange(end.year, end.month)[1]
    complete = all(month['observed'] for month in data['coverage'])
    if len(index) < len(records):
        warning += ' Some inventory groups have incomplete or duplicate identifiers.'
    for row in data['rows']:
        record = index.pop(product_key(row.pop('ids')), None)
        apply_stock(row, record, complete, days, months, filters)
    for record in index.values():
        if not record['stock'] or record['stock'] <= 0:
            continue
        row = dict(labels=[record[f'label{i}'] or 'Unspecified' for i in range(depth)],
                   abc=None, xyz=None, cell='Unclassified', monthly=[0 if m['observed'] else None for m in data['coverage']],
                   active=0, deviation=0 if complete else None, cv=None, contribution=0, **dict.fromkeys(METRICS, 0))
        apply_stock(row, record, complete, days, months, filters)
        data['rows'].append(row)
    if len(data['rows']) > sales.MAX_SIBLINGS:
        raise sales.SourceDataError('Too many combined groups. Narrow filters or choose a higher grouping.')
    total = sum(row.get('recorded') or 0 for row in data['rows'])
    for row in data['rows']:
        if total and row.get('recorded') is not None:
            row['capital_share'] = 100 * row['recorded'] / total
            row['share_gap'] = row['capital_share'] - row['contribution']
    data['inventory'] = dict(oldest=oldest.isoformat() if oldest else None,
                             newest=newest.isoformat() if newest else None, warning=warning,
                             low=filters['low'], high=filters['high'])


def apply_stock(row, record, complete, days, months, filters):
    row.update(valuation(record))
    for field in ('stock', 'stock_weight', 'provision', 'provision_weight'):
        row[field] = record[field] if record else None
    stock, sold = row['stock'], row['pieces']
    row.update(excess_weight=None, gap=None, cover_days=None, cover_months=None, status='Unavailable', action='Check stock match')
    if stock is None:
        return
    if row['provision'] is not None:
        row['gap'] = row['provision'] - stock
    if not complete:
        row.update(status='Incomplete sales', action='Verify coverage')
    elif sold == 0 and stock > 0:
        row.update(cell='Non-moving', status='Non-moving', action='Review transfer or hold purchases')
    elif sold <= 0:
        row.update(status='No demand', action='Review assortment')
    else:
        row['cover_days'] = Decimal(stock) * days / sold
        row['cover_months'] = Decimal(stock) * months / sold
        if stock == 0:
            row.update(status='Potential stockout', action='Verify availability and replenish' if row['cell'] == 'AX'
                       else 'Check demand before replenishing')
        elif row['cover_days'] < filters['low']:
            row.update(status='Low cover', action='Prioritize replenishment' if row['abc'] == 'A'
                       else 'Review replenishment')
        elif row['cover_days'] > filters['high']:
            if row['stock_weight'] is not None:
                row['excess_weight'] = row['stock_weight'] * (1 - filters['high'] / row['cover_days'])
            row.update(status='Excess cover', action='Review transfer' if row['cell'] == 'CZ' else 'Review open orders')
        else:
            row.update(status='Within range', action='Monitor demand')
