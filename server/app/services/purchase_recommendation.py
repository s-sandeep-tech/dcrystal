"""Read-only purchasing scenarios. Never interpret unverified supply as zero."""
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from math import isfinite
import os
import json

from sqlalchemy import text

from app.extensions import db
from app.services import sales_xyz_drilldown as abc
from app.services.sales_stock_composition_analysis_for_purchase_plan import compute_ratio, compute_turn_ratio

MAX_LEAVES = 500000
BRANCH_PAGE_SIZE = 50
ISSUE_LABELS = {
    'stock_unmatched': 'Stock row not matched',
    'stock_identifiers': 'Missing branch/product identifiers',
    'stock_source': 'Stock source unavailable',
    'stock_quantity': 'Missing in-shop stock quantity',
    'stock_invalid': 'Invalid physical stock',
    'demand': 'Missing or invalid demand quantity',
    'policy': 'Missing lead time, review interval or safety days',
    'weight': 'Missing sold weight per piece',
}
STOCK_TABLE = 'provision_stock_raw_snapshot'
STOCK_MEASURES = ('in_shop_pcs', 'in_shop_wt', 'prov_pieces', 'prov_gr_wt',
                  'in_transit', 'in_transit_wt', 'order_only', 'order_only_wt', 'req_only')
BASE_WARNINGS = [
    'Provisional scenario: reservations and confirmed receipt dates are unavailable. No incoming supply is deducted.',
    'Order-only, transit and requests are shown separately; their overlap and availability are unverified.',
    'Physical stock is the current local extract, not historical stock at the ABC end date. Row update times do not certify extract freshness; stock usability is unverified.',
    'Demand includes zero-sale calendar days. Branch opening dates and lost demand during stockouts are not verified.',
    'Provision is an assortment allocation, not available physical stock. Weight is gross weight.',
    'Supplier minimum quantities, order multiples and supplier/product lead-time mapping are unverified. Scenario inputs are entered by the buyer.',
]


def decimal_input(args, name, maximum, *, optional=False):
    value = args.get(name, '').strip()
    if not value and optional:
        return None
    try:
        result = Decimal(value or '0')
        if not result.is_finite() or result < 0 or result > maximum:
            raise ValueError()
        return result
    except (InvalidOperation, ValueError):
        raise ValueError(f'{name.replace("_", " ").title()} must be between 0 and {maximum}.') from None


def parse_request(args):
    filters = abc.parse_filters(args)
    for field, values in {**filters['selections'], **filters['all_selections']}.items():
        if field == 'range_weight':
            for value in values:
                try:
                    number = Decimal(value)
                    if not number.is_finite() or number < 0:
                        raise ValueError()
                except (InvalidOperation, ValueError):
                    raise ValueError('Weight range filters must be finite non-negative numbers.') from None
    demand_start = date.fromisoformat(args.get('demand_start') or filters['start'].isoformat())
    demand_end = date.fromisoformat(args.get('demand_end') or filters['end'].isoformat())
    if demand_end < demand_start or (demand_end - demand_start).days > 365:
        raise ValueError('Choose a demand period of at most 366 days.')
    for end in (filters['end'], demand_end):
        if end > abc.defaults()[1]:
            raise ValueError('Sales periods cannot end in the future.')
    parent = abc.parse_parent(args.get('parent', '[]'), filters['hierarchy'])
    return filters, {
        'demand_start': demand_start, 'demand_end': demand_end,
        'days': (demand_end - demand_start).days + 1,
        'lead_days': decimal_input(args, 'lead_days', 365, optional=True),
        'review_days': decimal_input(args, 'review_days', 365, optional=True),
        'safety_days': decimal_input(args, 'safety_days', 365, optional=True),
        'minimum_display': decimal_input(args, 'minimum_display', 100000),
    }, parent


def dimensions(filters):
    # Keep repeated hierarchy levels in the UI, but SELECT each source column once.
    return list(dict.fromkeys((*abc.HIERARCHIES[filters['hierarchy']], *abc.DETAILS)))


def normal_id(value, field):
    if value is None:
        return None
    if field == 'range_weight':
        try:
            number = Decimal(str(value))
            if not number.is_finite():
                raise ValueError()
            return str(number.normalize())
        except (InvalidOperation, ValueError):
            raise ValueError('Invalid weight range identifier.') from None
    value = str(value).strip()
    if not value:
        return None
    if field.endswith('_id'):
        try:
            number = Decimal(value)
            if number.is_finite() and number == number.to_integral_value():
                return str(int(number))
        except InvalidOperation:
            pass
    return value


def branch_options(cur, filters, settings):
    """Respect current server visibility and filters, excluding branch choice itself."""
    required = {'branch_id', 'location_name', 'trans_type', 'trans_date', 'date', 'make', 'section'}
    required.update(filters['selections'])
    required.update(filters['all_selections'])
    required.update(filters.get('owner_visibility', {}).get('columns', []))
    abc.validate_columns(cur, required)
    broad = deepcopy(filters)
    broad['start'] = min(filters['start'], settings['demand_start'])
    broad['end'] = max(filters['end'], settings['demand_end'])
    where, params = abc.where_clause(broad)
    cur.execute(f'''SELECT branch_id::text AS value,
        COALESCE(MIN(NULLIF(BTRIM(location_name::text), '')), branch_id::text) AS label
        FROM {abc.SOURCE} WHERE {where} AND branch_id IS NOT NULL
        GROUP BY branch_id::text ORDER BY label, value''', params)
    return [dict(row) for row in cur.fetchall()]


def local_branch_options(filters):
    """Fallback names from synced stock, with the same branch authority scope."""
    if filters.get('owner_visibility', {}).get('columns'):
        return []  # Local stock cannot enforce owner visibility.
    conditions, params = ['branch_id IS NOT NULL'], {}
    for field, column in (('branch_id', 'branch_id'), ('branch_type', 'branch_type'), ('state_name', 'state')):
        values = filters['selections'].get(field, filters['all_selections'].get(field, []))
        keys = []
        for value in values:
            name = f'p{len(params)}'
            params[name] = normal_id(value, field) if field.endswith('_id') else value
            keys.append(':' + name)
        if field in filters['all_selections']:
            conditions.append(f'"{column}" IS NOT NULL')
            if keys:
                conditions.append(f'CAST("{column}" AS TEXT) NOT IN ({", ".join(keys)})')
        elif keys:
            conditions.append(f'CAST("{column}" AS TEXT) IN ({", ".join(keys)})')
    rows = db.session.execute(text(f'''SELECT CAST(branch_id AS TEXT) AS value,
        COALESCE(MIN(NULLIF(TRIM(location), '')), CAST(branch_id AS TEXT)) AS label
        FROM {STOCK_TABLE} WHERE {" AND ".join(conditions)}
        GROUP BY branch_id ORDER BY label, value'''), params).mappings().all()
    return [dict(row) for row in rows]


def fetch_sales(cur, filters, settings):
    dims = dimensions(filters)
    required = {'branch_id', 'location_name', 'pieces', 'gross_weight', 'turn_over', 'tsk',
                'trans_type', 'trans_date', 'date', 'make', 'section'}
    required.update(filters['selections'])
    required.update(filters['all_selections'])
    required.update(filters.get('owner_visibility', {}).get('columns', []))
    required.update(c for key, label, _ in dims for c in (key, label))
    abc.validate_columns(cur, required)
    broad = deepcopy(filters)
    broad['start'] = min(filters['start'], settings['demand_start'])
    broad['end'] = max(filters['end'], settings['demand_end'])
    where, params = abc.where_clause(broad)
    sales_date = 'COALESCE(trans_date::date, date)'
    period = f'{sales_date} BETWEEN %s AND %s'
    cols = ['branch_id::text AS branch_id', 'MIN(location_name) AS branch_label']
    groups = ['branch_id::text']
    for index, (key, label, _) in enumerate(dims):
        cols += [f'"{key}"::text AS d{index}',
                 f'MIN(NULLIF(BTRIM("{label}"::text), \'\')) AS l{index}']
        groups.append(f'"{key}"::text')
    metric_params = []
    for name in ('pieces', 'weight'):
        column = 'pieces' if name == 'pieces' else 'gross_weight'
        cols.append(f"COALESCE(SUM({column}::numeric) FILTER (WHERE trans_type = 'INVOICE' AND {period}), 0) AS {name}")
        metric_params += [filters['start'], filters['end']]
    sign = os.getenv('SALES_PREDICTION_RETURN_SIGN', 'signed')
    if sign not in {'signed', 'positive'}:
        raise abc.SourceDataError('Invalid sales return-sign configuration.')
    multiplier, invalid_sign = (1, '> 0') if sign == 'signed' else (-1, '< 0')
    cols.append(f"COALESCE(SUM(CASE WHEN trans_type = 'SR' THEN turn_over::numeric * {multiplier} ELSE turn_over::numeric END) FILTER (WHERE {period}), 0) AS turnover")
    metric_params += [filters['start'], filters['end']]
    cols.append(f'COALESCE(SUM(tsk::numeric) FILTER (WHERE {period}), 0) AS tsk')
    metric_params += [filters['start'], filters['end']]
    cols.append(f"COUNT(*) FILTER (WHERE {period} AND (turn_over IS NULL OR (trans_type = 'SR' AND turn_over {invalid_sign}))) AS invalid_rows")
    metric_params += [filters['start'], filters['end']]
    for alias, column in (('demand_pieces', 'pieces'), ('demand_weight', 'gross_weight')):
        cols.append(f"COALESCE(SUM({column}::numeric) FILTER (WHERE trans_type = 'INVOICE' AND {period}), 0) AS {alias}")
        metric_params += [settings['demand_start'], settings['demand_end']]
    cols.append(f"COUNT(*) FILTER (WHERE trans_type = 'INVOICE' AND {period} AND (pieces IS NULL OR gross_weight IS NULL OR pieces < 0 OR gross_weight < 0)) AS missing_demand")
    metric_params += [settings['demand_start'], settings['demand_end']]
    cur.execute(f'SELECT {", ".join(cols)} FROM {abc.SOURCE} WHERE {where} '
                f'GROUP BY {", ".join(groups)} LIMIT {MAX_LEAVES + 1}', metric_params + params)
    rows = cur.fetchall()
    if len(rows) > MAX_LEAVES:
        raise abc.SourceDataError('This selection exceeds 500,000 branch/product combinations. Choose branches in Planning inputs or narrow the product filters.')
    if any(r['invalid_rows'] for r in rows):
        raise abc.SourceDataError('Source turnover is missing or sales-return signs differ from configuration.')
    if any(not isfinite(float(r[key])) for r in rows for key in ('pieces', 'weight', 'turnover', 'tsk')):
        raise abc.SourceDataError('Sales source contains invalid numeric values.')
    return rows


def fetch_stock(filters):
    """Local latest snapshot. Owner-scoped stock fails closed without owner IDs."""
    if filters.get('owner_visibility', {}).get('columns'):
        return [], None, 'Stock unavailable: this stock source cannot enforce make/collection owner visibility.'
    dims = dimensions(filters)
    mapping = {'location_name': 'location', 'state_name': 'state'}
    selected_fields = set(filters['selections']) | set(filters['all_selections'])
    # Invoice/return attributes describe sales transactions, not a stock partition.
    selected_fields -= {'trans_type', 'invoice_type'}
    fields = {field: mapping.get(field, field) for field in selected_fields}
    required = {'snapshot_date', 'branch_id', 'location', 'make', 'section', *STOCK_MEASURES}
    required.update(fields.values())
    required.update(c for key, label, _ in dims for c in (key, label))
    if db.engine.dialect.name == 'postgresql':
        db.session.execute(text("SET LOCAL statement_timeout = '15s'"))
    schema = db.session.execute(text(f'SELECT * FROM {STOCK_TABLE} LIMIT 0'))
    missing = sorted(required - set(schema.keys()))
    if missing:
        return [], None, 'Stock source columns missing: ' + ', '.join(missing)
    # The sync atomically replaces this table. snapshot_date is a per-row source
    # update time, so filtering to MAX(snapshot_date) would discard valid stock.
    conditions, params = ['1 = 1'], {}
    for field, column in fields.items():
        values = filters['selections'].get(field, filters['all_selections'].get(field, []))
        names = []
        for value in values:
            name = f'p{len(params)}'
            params[name] = normal_id(value, field) if field.endswith('_id') else value
            names.append(':' + name)
        col = f'CAST("{column}" AS TEXT)'
        if field == 'range_weight':
            col = '"range_weight"'
            for name in names:
                params[name[1:]] = str(Decimal(params[name[1:]]))
            names = [f'CAST({name} AS NUMERIC)' for name in names]
        if field in filters['all_selections']:
            conditions.append(f'{col} IS NOT NULL')
            if names:
                conditions.append(f'{col} NOT IN ({", ".join(names)})')
        elif names:
            conditions.append(f'{col} IN ({", ".join(names)})')
    for field, values in filters['exclusions'].items():
        names = []
        for value in values:
            name = f'p{len(params)}'
            params[name] = value
            names.append(':' + name)
        conditions.append(f'UPPER(TRIM(COALESCE("{field}", \'\'))) NOT IN ({", ".join(names)})')
    cols = ['CAST(branch_id AS TEXT) AS branch_id', 'MIN(location) AS branch_label', 'MIN(snapshot_date) AS oldest_update']
    groups = ['CAST(branch_id AS TEXT)']
    for index, (key, label, _) in enumerate(dims):
        cols += [f'CAST("{key}" AS TEXT) AS d{index}', f'MIN(CAST("{label}" AS TEXT)) AS l{index}']
        groups.append(f'CAST("{key}" AS TEXT)')
    for measure in STOCK_MEASURES:
        # Missing quantity must propagate, including within an aggregated group.
        cols.append(f'CASE WHEN COUNT(*) = COUNT("{measure}") THEN SUM("{measure}") END AS {measure}')
    rows = db.session.execute(text(f'SELECT {", ".join(cols)} FROM {STOCK_TABLE} '
                                  f'WHERE {" AND ".join(conditions)} GROUP BY {", ".join(groups)} '
                                  f'LIMIT {MAX_LEAVES + 1}'), params).mappings().all()
    if len(rows) > MAX_LEAVES:
        raise abc.SourceDataError('This selection exceeds 500,000 stock combinations. Choose branches in Planning inputs or narrow the product filters.')
    if not rows:
        return [], None, 'No matching physical stock records. Available stock is unknown, not zero.'
    oldest = min((str(r['oldest_update']) for r in rows if r['oldest_update'] is not None), default=None)
    return [dict(r) for r in rows], oldest, None


def calculate_leaf(sales, stock, settings, *, stock_issue=None):
    sales = sales or {}
    missing = bool(sales.get('missing_demand'))
    dp = float(sales.get('demand_pieces', 0)) if not missing else None
    dw = float(sales.get('demand_weight', 0)) if not missing else None
    available = float(stock['in_shop_pcs']) if stock and stock['in_shop_pcs'] is not None else None
    weight = float(stock['in_shop_wt']) if stock and stock['in_shop_wt'] is not None else None
    flags = []
    issues = []
    if dp is None or dw is None or not isfinite(dp) or not isfinite(dw) or dp < 0 or dw < 0:
        dp = dw = None
        flags.append('Demand quantity is missing or invalid.')
        issues.append('demand')
    if available is None or weight is None:
        if stock is None:
            code, message = stock_issue or ('stock_unmatched', 'No stock row matches this branch/product combination. Stock is not assumed zero.')
        else:
            missing = [label for label, value in (('in-shop pieces', available), ('in-shop weight', weight)) if value is None]
            code, message = 'stock_quantity', 'Stock row matched, but ' + ' and '.join(missing) + ' is missing.'
        flags.append(message)
        issues.append(code)
    if (available is not None and (available < 0 or not isfinite(available))) or (weight is not None and (weight < 0 or not isfinite(weight))):
        available = weight = None
        flags.append('Negative or invalid physical stock; calculation blocked.')
        issues.append('stock_invalid')
    daily = dp / settings['days'] if dp is not None else None
    daily_weight = dw / settings['days'] if dw is not None else None
    policy = [settings[k] for k in ('lead_days', 'review_days', 'safety_days')]
    cover = float(sum(policy)) if all(v is not None for v in policy) else None
    if cover is None:
        flags.append('Enter lead time, review interval and safety days to calculate a scenario.')
        issues.append('policy')
    target_decimal = max(settings['minimum_display'], Decimal(str(dp)) * sum(policy) / settings['days']) if daily is not None and cover is not None else None
    raw_decimal = max(Decimal('0'), target_decimal - Decimal(str(available))) if target_decimal is not None and available is not None else None
    target = float(target_decimal) if target_decimal is not None else None
    raw = float(raw_decimal) if raw_decimal is not None else None
    suggested = int(raw_decimal.to_integral_value(rounding=ROUND_CEILING)) if raw_decimal is not None else None
    average = dw / dp if dp and dw is not None and dw > 0 else None
    estimate = suggested * average if suggested is not None and average is not None else (0 if suggested == 0 else None)
    if suggested and average is None:
        flags.append('Purchase weight unavailable: no positive sold weight per piece.')
        issues.append('weight')
    stock_cover = available / daily if available is not None and daily else None
    weight_cover = weight / daily_weight if weight is not None and daily_weight else None
    action = 'Data review'
    if daily is not None and available is not None and cover is not None:
        if daily == 0:
            action = 'Display review' if suggested else 'No demand'
        elif stock_cover < float(settings['lead_days']):
            action = 'Urgent — provisional'
        elif suggested:
            action = 'Reorder — provisional'
        else:
            action = 'Covered — provisional'
    result = {
        'demand_pieces': dp, 'demand_weight': dw, 'daily_pieces': daily, 'daily_weight': daily_weight,
        'available_pieces': available, 'available_weight': weight,
        'cover_days': stock_cover, 'weight_cover_days': weight_cover, 'target_cover_days': cover,
        'target_pieces': target, 'raw_requirement': raw, 'suggested_pieces': suggested,
        'suggested_weight': estimate, 'average_piece_weight': average,
        'confirmed_incoming': None, 'action': action, 'flags': flags, 'provisional': True,
        'data_issues': issues,
    }
    for key in STOCK_MEASURES[2:]:
        result[key] = float(stock[key]) if stock and stock.get(key) is not None else None
        if result[key] is not None and (not isfinite(result[key]) or result[key] < 0):
            result[key] = None
            flags.append(f'Invalid {key.replace("_", " ")} measure; shown as unknown.')
    return result


SUM_FIELDS = ('demand_pieces', 'demand_weight', 'daily_pieces', 'daily_weight', 'available_pieces',
              'available_weight', 'target_pieces', 'raw_requirement', 'suggested_pieces',
              'suggested_weight', *STOCK_MEASURES[2:])


class Summary:
    """Accumulate exact leaf totals without retaining every calculated leaf."""
    def __init__(self):
        self.values = dict.fromkeys(SUM_FIELDS, 0.)
        self.flags = set()
        self.actions = set()
        self.count = 0
        self.incomplete = 0
        self.issue_counts = {}
        self.stock_matched = 0
        self.stock_unmatched = 0
        self.stock_records = 0
        self.reported_stock = {'reported_stock_pieces': 0., 'reported_stock_weight': 0.}

    def add(self, leaf):
        self.count += 1
        self.incomplete += leaf['suggested_pieces'] is None
        self.flags.update(leaf['flags'])
        self.actions.add(leaf['action'])
        for code in set(leaf.get('data_issues', [])):
            self.issue_counts[code] = self.issue_counts.get(code, 0) + 1
        if leaf.get('stock_match') == 'matched':
            self.stock_matched += 1
        elif leaf.get('stock_match'):
            self.stock_unmatched += 1
        if leaf.get('stock_record_present'):
            self.stock_records += 1
            for key in self.reported_stock:
                value = leaf.get(key)
                self.reported_stock[key] = self.reported_stock[key] + value if self.reported_stock[key] is not None and value is not None else None
        for key in SUM_FIELDS:
            value = leaf[key]
            self.values[key] = self.values[key] + value if self.values[key] is not None and value is not None else None

    def finish(self, settings):
        result = dict(self.values)
        for target, numerator, denominator in (
            ('cover_days', 'available_pieces', 'daily_pieces'),
            ('weight_cover_days', 'available_weight', 'daily_weight'),
            ('average_piece_weight', 'demand_weight', 'demand_pieces'),
        ):
            result[target] = result[numerator] / result[denominator] if result[numerator] is not None and result[denominator] else None
        policy = [settings[k] for k in ('lead_days', 'review_days', 'safety_days')]
        result.update(
            target_cover_days=float(sum(policy)) if all(v is not None for v in policy) else None,
            flags=sorted(self.flags), action=next(iter(self.actions)) if len(self.actions) == 1 else 'Mixed — inspect branches',
            provisional=True, confirmed_incoming=None, branch_count=self.count, incomplete_count=self.incomplete,
            stock_matched_count=self.stock_matched, stock_unmatched_count=self.stock_unmatched,
            data_issue_counts=dict(self.issue_counts),
        )
        result.update({key: value if self.stock_records else None for key, value in self.reported_stock.items()})
        if self.incomplete:
            result['action'] = 'Data review'
        return result


def summarize(leaves, settings):
    summary = Summary()
    for leaf in leaves:
        summary.add(leaf)
    return summary.finish(settings)


def parse_branch_page(args, filters, parent):
    try:
        page = int(args.get('branch_page', '1'))
        if page < 1 or page > 10000:
            raise ValueError()
        raw = args.get('branch_row')
        if raw is None:
            if page != 1:
                raise ValueError()
            return None, page
        row = json.loads(raw)
        levels = abc.HIERARCHIES[filters['hierarchy']]
        if len(parent) == len(levels):
            if not isinstance(row, list) or len(row) != 2:
                raise ValueError()
            if any(v is not None and (not isinstance(v, str) or len(v) > 200) for v in row):
                raise ValueError()
        elif row is not None:
            if not isinstance(row, str) or len(row) > 200:
                raise ValueError()
            row = normal_id(row, levels[len(parent)][0])
        return json.dumps(row, separators=(',', ':')), page
    except (ValueError, TypeError):
        raise ValueError('Invalid branch detail page.') from None


def build_report(sales_rows, stock_rows, filters, settings, parent=(), stock_date=None, stock_error=None,
                 *, branch_row=None, branch_page=1):
    dims = dimensions(filters)
    levels = abc.HIERARCHIES[filters['hierarchy']]
    positions = {dim[0]: i for i, dim in enumerate(dims)}
    normalized_parent = tuple(normal_id(value, levels[i][0]) for i, value in enumerate(parent))
    depth = len(parent)
    ancestors = [{'label': 'Unavailable product group', 'path': list(normalized_parent[:i])}
                 for i in range(1, depth + 1)]

    def key(row):
        return (normal_id(row['branch_id'], 'branch_id'), *(normal_id(row[f'd{i}'], dim[0]) for i, dim in enumerate(dims)))

    def indexed(rows, metrics):
        result = {}
        for row in rows:
            identity = key(row)
            if identity not in result:
                result[identity] = row
                continue
            # Copy only colliding normalized keys; never mutate caller rows.
            existing = dict(result[identity])
            for metric in metrics:
                left, right = existing.get(metric), row.get(metric)
                existing[metric] = left + right if left is not None and right is not None else None
            result[identity] = existing
        return result

    sales = indexed(sales_rows, ('pieces', 'weight', 'turnover', 'tsk', 'demand_pieces', 'demand_weight', 'missing_demand', 'invalid_rows'))
    stock = indexed(stock_rows, STOCK_MEASURES)
    identities = sales.keys() | stock.keys()
    if len(identities) > MAX_LEAVES:
        raise abc.SourceDataError('This selection exceeds 500,000 combined stock/sales combinations. Choose branches in Planning inputs or narrow the product filters.')
    nodes = {}
    warnings = list(BASE_WARNINGS)
    if stock_error:
        warnings.append(stock_error)
    if filters['selections'].get('invoice_type') or filters['all_selections'].get('invoice_type') is not None or filters['selections'].get('trans_type'):
        warnings.append('Transaction filters restrict sales only; physical stock is not partitioned by invoice or transaction type.')
    if stock_date:
        age = (abc.defaults()[1] - datetime.fromisoformat(stock_date).date()).days
        if age > 1:
            warnings.append(f'Oldest matching stock row update is {age} days old. Verify current stock before using quantities.')
    overall = Summary()
    for identity in sorted(identities, key=str):
        s, st = sales.get(identity), stock.get(identity)
        row = s or st
        source_stock = st
        missing_identifiers = [label for part, label in zip(identity, ['Branch', *(dim[2] for dim in dims)]) if part is None]
        stock_issue = None
        if missing_identifiers:
            stock_issue = ('stock_identifiers', 'Missing matching identifiers: ' + ', '.join(missing_identifiers) + '. Stock cannot be assigned reliably.')
            st = None
        elif st is None and stock_error:
            stock_issue = ('stock_source', stock_error)
        leaf = calculate_leaf(s, st, settings, stock_issue=stock_issue)
        leaf['stock_match'] = 'matched' if st is not None else stock_issue[0] if stock_issue else 'stock_unmatched'
        leaf['stock_record_present'] = source_stock is not None
        for target, measure in (('reported_stock_pieces', 'in_shop_pcs'), ('reported_stock_weight', 'in_shop_wt')):
            value = source_stock.get(measure) if source_stock else None
            leaf[target] = float(value) if value is not None and isfinite(float(value)) and value >= 0 else None
        overall.add(leaf)
        hierarchy_path = tuple(identity[1 + positions[dim[0]]] for dim in levels)
        for i in range(1, depth + 1):
            if hierarchy_path[:i] == normalized_parent[:i]:
                pos = positions[levels[i - 1][0]]
                ancestors[i - 1]['label'] = str(row.get(f'l{pos}') or row[f'd{pos}'] or 'Unspecified')
        # Build only the requested sibling level, not the whole expanded tree.
        if hierarchy_path[:depth] != normalized_parent:
            continue
        if depth < len(levels):
            path = hierarchy_path[:depth + 1]
            pos = positions[levels[depth][0]]
            label = row.get(f'l{pos}') or row[f'd{pos}'] or 'Unspecified'
        else:
            detail = tuple(identity[1 + positions[dim[0]]] for dim in abc.DETAILS)
            path = (*hierarchy_path, detail)
            label = ' / '.join(row.get(f'l{positions[d[0]]}') or 'Unspecified' for d in abc.DETAILS)
        node = nodes.get(path)
        if node is None:
            if len(nodes) >= abc.MAX_SIBLINGS:
                raise abc.SourceDataError('Too many product groups at this level. Select branches or narrow the product filters.')
            node = nodes[path] = {
                'id': path[-1], 'label': str(label), 'path': list(path),
                'pieces': 0., 'weight': 0., 'turnover': 0., 'profit': 0., 'tsk': 0.,
                '_summary': Summary(), 'branches': [],
                'branch_page': branch_page if json.dumps(path[-1], separators=(',', ':')) == branch_row else 1,
            }
        for metric in ('pieces', 'weight', 'turnover', 'tsk'):
            node[metric] += float((s or {}).get(metric, 0))
        node['profit'] = node['tsk']
        offset = (node['branch_page'] - 1) * BRANCH_PAGE_SIZE
        index = node['_summary'].count
        node['_summary'].add(leaf)
        if offset <= index < offset + BRANCH_PAGE_SIZE:
            leaf.update(branch_id=row['branch_id'], branch_label=row.get('branch_label') or 'Unspecified')
            leaf['product_label'] = ' / '.join(str(row.get(f'l{i}') or row.get(f'd{i}') or 'Unspecified') for i in range(len(dims)))
            node['branches'].append(leaf)
    total = overall.finish(settings) if overall.count else None
    if total and total['stock_unmatched_count']:
        warnings.append(f"Stock matching: {total['stock_matched_count']} matched and {total['stock_unmatched_count']} unmatched branch/product combinations. Purchase totals remain unknown where required stock cannot be matched. Reported stock is shown separately and is not substituted into purchase calculations.")
    rows = list(nodes.values())
    abc.assign_categories(rows)
    for node in rows:
        summary = node.pop('_summary')
        node.update(summary.finish(settings))
        node['branches_total'] = summary.count
        node['branch_pages'] = max(1, (summary.count + BRANCH_PAGE_SIZE - 1) // BRANCH_PAGE_SIZE)
        if node['branch_page'] > node['branch_pages']:
            raise ValueError('Branch detail page is out of range.')
        node['sales_share'] = compute_ratio(node['demand_weight'], total['demand_weight'])
        node['stock_share'] = compute_ratio(node['available_weight'], total['available_weight'])
        node['provision_share'] = compute_ratio(node['prov_gr_wt'], total['prov_gr_wt'])
        node['mix_gap'] = node['sales_share'] - node['stock_share'] if node['sales_share'] is not None and node['stock_share'] is not None else None
        node['provision_shortfall'] = max(0, node['prov_pieces'] - node['available_pieces']) if node['prov_pieces'] is not None and node['available_pieces'] is not None else None
        annual = node['demand_weight'] * 365 / settings['days'] if node['demand_weight'] is not None else None
        node['provision_turn'] = compute_turn_ratio(annual, node['prov_gr_wt'])
        node['shop_turn'] = compute_turn_ratio(annual, node['available_weight'])
        node['weight'] /= 1000
    return {
        'rows': rows, 'total': total, 'ancestors': ancestors, 'issue_labels': ISSUE_LABELS,
        'level': levels[depth][2] if depth < len(levels) else 'Type / Wide Range',
        'leaf': depth == len(levels), 'warnings': warnings,
        'stock_date': stock_date, 'abc_start': filters['start'].isoformat(), 'abc_end': filters['end'].isoformat(),
        'settings': {k: (v.isoformat() if isinstance(v, date) else float(v) if isinstance(v, Decimal) else v) for k, v in settings.items()},
        'comparison_scope': 'Overall filtered demand/stock for composition; siblings within each parent for ABC.',
    }
