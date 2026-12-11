import unittest
import importlib.util
from pathlib import Path
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from flask import Flask
from werkzeug.datastructures import MultiDict

from app.extensions import db
from app.models.snapshots import ProvisionStockRawSnapshot
from app.services import purchase_recommendation as report
from app.dashboard.routes import purchase_recommendation as routes


def request_settings(**overrides):
    return report.parse_request(MultiDict({
        'start': '2026-04-01', 'end': '2026-06-29',
        'lead_days': '10', 'review_days': '7', 'safety_days': '5', **overrides,
    }))


def sales_row(filters, *, branch='1', product='1', pieces=180, weight=1440):
    result = dict(branch_id=branch, branch_label='Shop ' + branch, pieces=pieces, weight=weight,
                  turnover=100, tsk=10, demand_pieces=pieces, demand_weight=weight,
                  invalid_rows=0, missing_demand=0)
    for i, dim in enumerate(report.dimensions(filters)):
        result[f'd{i}'] = product if i == 0 else '1'
        result[f'l{i}'] = f'{dim[2]} {result[f"d{i}"]}'
    return result


def stock_row(sales, pieces=30, weight=240):
    result = {k: v for k, v in sales.items() if k.startswith(('d', 'l')) or k in ('branch_id', 'branch_label')}
    result.update(dict.fromkeys(report.STOCK_MEASURES, 0))
    result.update(in_shop_pcs=pieces, in_shop_wt=weight, prov_pieces=50, prov_gr_wt=400,
                  in_transit=8, order_only=8, req_only=3)
    return result


class CalculationTests(unittest.TestCase):
    def test_transparent_scenario_and_unverified_incoming_not_deducted(self):
        filters, settings, _ = request_settings()
        sales = sales_row(filters)
        row = report.calculate_leaf(sales, stock_row(sales), settings)
        self.assertEqual(settings['days'], 90)
        self.assertEqual(row['daily_pieces'], 2)
        self.assertEqual(row['cover_days'], 15)
        self.assertEqual(row['target_pieces'], 44)
        self.assertEqual(row['suggested_pieces'], 14)
        self.assertEqual(row['suggested_weight'], 112)
        self.assertIsNone(row['confirmed_incoming'])
        self.assertTrue(row['provisional'])

    def test_missing_policy_or_stock_blocks_quantity_but_zero_is_valid(self):
        filters, settings, _ = request_settings()
        s = sales_row(filters)
        self.assertIsNone(report.calculate_leaf(s, None, settings)['suggested_pieces'])
        self.assertEqual(report.calculate_leaf(s, stock_row(s, 0, 0), settings)['suggested_pieces'], 44)
        settings['lead_days'] = None
        row = report.calculate_leaf(s, stock_row(s), settings)
        self.assertIsNone(row['suggested_pieces'])
        self.assertEqual(row['cover_days'], 15)

    def test_zero_demand_minimum_display_and_negative_stock(self):
        filters, settings, _ = request_settings(minimum_display='3')
        s = sales_row(filters, pieces=0, weight=0)
        row = report.calculate_leaf(s, stock_row(s, 0, 0), settings)
        self.assertEqual(row['suggested_pieces'], 3)
        self.assertEqual(row['action'], 'Display review')
        self.assertIsNone(row['cover_days'])
        self.assertIsNone(row['suggested_weight'])
        self.assertIsNone(report.calculate_leaf(s, stock_row(s, -1, 1), settings)['suggested_pieces'])

    def test_missing_demand_quantity_blocks_recommendation(self):
        filters, settings, _ = request_settings()
        s = sales_row(filters); s['missing_demand'] = 1
        self.assertIsNone(report.calculate_leaf(s, stock_row(s), settings)['suggested_pieces'])

    def test_leaf_rounding_and_surplus_do_not_cancel_another_branch_shortage(self):
        filters, settings, _ = request_settings(lead_days='1', review_days='0', safety_days='0')
        a = sales_row(filters, pieces=1, weight=8)
        b = sales_row(filters, branch='2', pieces=1, weight=8)
        result = report.build_report([a, b], [stock_row(a, 0, 0), stock_row(b, 100, 800)], filters, settings)
        self.assertEqual(result['rows'][0]['suggested_pieces'], 1)
        self.assertEqual(result['total']['suggested_pieces'], 1)
        self.assertEqual(result['rows'][0]['action'], 'Mixed — inspect branches')

    def test_incomplete_leaf_makes_parent_total_unknown(self):
        filters, settings, _ = request_settings()
        a = sales_row(filters)
        b = sales_row(filters, branch='2')
        result = report.build_report([a, b], [stock_row(a)], filters, settings)
        self.assertIsNone(result['rows'][0]['suggested_pieces'])
        self.assertIsNone(result['total']['suggested_pieces'])
        self.assertEqual(result['total']['incomplete_count'], 1)
        self.assertIsNone(result['rows'][0]['stock_share'])
        self.assertEqual(result['total']['stock_matched_count'], 1)
        self.assertEqual(result['total']['stock_unmatched_count'], 1)
        self.assertEqual(result['total']['reported_stock_pieces'], 30)
        self.assertEqual(result['total']['data_issue_counts'], {'stock_unmatched': 1})
        self.assertEqual(result['rows'][0]['action'], 'Data review')

    def test_numeric_id_formatting_does_not_create_false_stock_mismatches(self):
        filters, settings, _ = request_settings()
        sales = sales_row(filters)
        stock = stock_row(sales)
        sales['branch_id'] = '1.000'
        for i, (key, _, _) in enumerate(report.dimensions(filters)):
            if key.endswith('_id'):
                sales[f'd{i}'] = '01.000'
        result = report.build_report([sales], [stock], filters, settings)
        self.assertEqual(result['total']['stock_matched_count'], 1)
        self.assertEqual(result['total']['stock_unmatched_count'], 0)
        self.assertEqual(result['total']['suggested_pieces'], 14)

    def test_missing_identifiers_and_missing_quantity_have_distinct_diagnostics(self):
        filters, settings, _ = request_settings()
        sales = sales_row(filters); stock = stock_row(sales)
        stock['in_shop_pcs'] = None
        result = report.build_report([sales], [stock], filters, settings)
        self.assertEqual(result['total']['data_issue_counts'], {'stock_quantity': 1})
        self.assertEqual(result['total']['stock_matched_count'], 1)
        self.assertIsNone(result['total']['suggested_pieces'])
        self.assertIn('in-shop pieces is missing', result['rows'][0]['flags'][0])
        stock = stock_row(sales)
        stock['d0'] = sales['d0'] = None
        result = report.build_report([sales], [stock], filters, settings)
        self.assertEqual(result['total']['data_issue_counts'], {'stock_identifiers': 1})
        self.assertIn('Section', result['rows'][0]['flags'][0])
        self.assertEqual(result['total']['reported_stock_pieces'], 30)
        self.assertIsNone(result['total']['suggested_pieces'])

    def test_stock_source_failure_has_explicit_diagnostic(self):
        filters, settings, _ = request_settings()
        result = report.build_report([sales_row(filters)], [], filters, settings,
                                     stock_error='Stock source unavailable.')
        self.assertEqual(result['total']['data_issue_counts'], {'stock_source': 1})
        self.assertIsNone(result['total']['reported_stock_pieces'])

    def test_abc_preserves_full_sibling_scope_and_stock_only_rows(self):
        filters, settings, _ = request_settings()
        a = sales_row(filters, pieces=80)
        b = sales_row(filters, product='2', pieces=15)
        c = sales_row(filters, product='3', pieces=5)
        d = sales_row(filters, product='4', pieces=0)
        result = report.build_report([a, b, c], [stock_row(s) for s in (a, b, c, d)], filters, settings)
        self.assertEqual([r['categories']['pieces'] for r in result['rows']], ['A', 'B', 'C', 'Unclassified'])
        self.assertEqual(result['rows'][0]['weight'], 1.44)
        selected = report.build_report([a, b, c], [stock_row(s) for s in (a, b, c, d)], filters, settings, ['2'])
        self.assertEqual(selected['rows'][0]['label'], 'Purity 1')
        self.assertEqual(selected['total']['suggested_pieces'], result['total']['suggested_pieces'])

    def test_weight_range_matching_uses_numeric_identity_and_missing_ids_fail_closed(self):
        filters, settings, _ = request_settings()
        a = sales_row(filters); st = stock_row(a)
        idx = next(i for i, d in enumerate(report.dimensions(filters)) if d[0] == 'range_weight')
        a[f'd{idx}'] = '1.0000'; st[f'd{idx}'] = '1.000'
        self.assertEqual(report.build_report([a], [st], filters, settings)['total']['suggested_pieces'], 14)
        a['d0'] = st['d0'] = None
        self.assertIsNone(report.build_report([a], [st], filters, settings)['total']['suggested_pieces'])

    def test_numeric_and_date_validation(self):
        for values in ({'lead_days': 'NaN'}, {'review_days': '-1'}, {'safety_days': '366'},
                       {'demand_end': '2026-03-01'}, {'demand_start': '2024-01-01'},
                       {'end': '2099-01-01'}, {'parent': '[123]'}, {'range_weight': 'NaN'}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                request_settings(**values)

    def test_sales_query_parameterization_and_independent_periods(self):
        filters, settings, _ = request_settings(demand_start='2026-05-01')
        filters['selections']['collection_id'] = ["1'); DROP TABLE x; --"]
        cursor = MagicMock(); cursor.fetchall.return_value = []
        with patch.object(report.abc, 'validate_columns'):
            report.fetch_sales(cursor, filters, settings)
        sql, params = cursor.execute.call_args.args
        self.assertNotIn('DROP TABLE', sql)
        self.assertIn(filters['selections']['collection_id'], params)
        self.assertIn(settings['demand_start'], params)
        self.assertIn('LIMIT 500001', sql)
        self.assertEqual(sql.count('%s'), len(params))

    def test_all_hierarchies_reconcile(self):
        for hierarchy in report.abc.HIERARCHIES:
            with self.subTest(hierarchy=hierarchy):
                filters, settings, _ = request_settings(hierarchy=hierarchy)
                s = sales_row(filters)
                result = report.build_report([s], [stock_row(s)], filters, settings)
                self.assertEqual(result['total']['suggested_pieces'], 14)

    def test_equivalent_weight_ranges_merge_without_losing_sales_or_stock(self):
        filters, settings, _ = request_settings()
        a = sales_row(filters, pieces=90, weight=720)
        b = sales_row(filters, pieces=90, weight=720)
        idx = next(i for i, dim in enumerate(report.dimensions(filters)) if dim[0] == 'range_weight')
        a[f'd{idx}'] = '1.0'; b[f'd{idx}'] = '1.000'
        result = report.build_report([a, b], [stock_row(a, 15, 120), stock_row(b, 15, 120)], filters, settings)
        self.assertEqual(result['rows'][0]['pieces'], 180)
        self.assertEqual(result['rows'][0]['available_pieces'], 30)
        self.assertEqual(result['rows'][0]['suggested_pieces'], 14)

    def test_decimal_rounding_does_not_create_an_extra_piece(self):
        filters, settings, _ = request_settings(demand_end='2026-04-03', lead_days='3', review_days='0', safety_days='0')
        s = sales_row(filters, pieces=2, weight=16)
        self.assertEqual(report.calculate_leaf(s, stock_row(s, 0, 0), settings)['suggested_pieces'], 2)

    def test_nonfinite_demand_and_stock_are_flagged(self):
        filters, settings, _ = request_settings()
        s = sales_row(filters); st = stock_row(s)
        s['demand_pieces'] = float('nan')
        self.assertIsNone(report.calculate_leaf(s, st, settings)['suggested_pieces'])
        s['demand_pieces'] = 180; st['in_shop_pcs'] = float('inf')
        self.assertIsNone(report.calculate_leaf(s, st, settings)['suggested_pieces'])

    def test_more_than_twenty_thousand_combinations_reconcile_with_bounded_details(self):
        filters, settings, _ = request_settings()
        sales = [sales_row(filters, branch=str(i)) for i in range(20001)]
        stock = [stock_row(row) for row in sales]
        result = report.build_report(sales, stock, filters, settings)
        self.assertEqual(result['total']['suggested_pieces'], 14 * len(sales))
        self.assertEqual(result['total']['branch_count'], len(sales))
        self.assertEqual(len(result['rows']), 1)
        row = result['rows'][0]
        self.assertEqual(row['branches_total'], 20001)
        self.assertEqual(len(row['branches']), 50)
        self.assertEqual(row['categories']['pieces'], 'A')
        next_page = report.build_report(sales, stock, filters, settings, branch_row='"1"', branch_page=2)
        second = next_page['rows'][0]
        self.assertEqual(second['branch_page'], 2)
        self.assertEqual(next_page['total'], result['total'])
        self.assertFalse({b['branch_id'] for b in row['branches']} & {b['branch_id'] for b in second['branches']})

    def test_branch_page_is_validated_for_normal_and_detail_rows(self):
        filters, _, parent = request_settings()
        for query in ({'branch_page': '0'}, {'branch_page': '2'}, {'branch_row': '{}'},
                      {'branch_row': '"1"', 'branch_page': 'NaN'}):
            with self.subTest(query=query), self.assertRaises(ValueError):
                report.parse_branch_page(MultiDict(query), filters, parent)
        self.assertEqual(report.parse_branch_page(MultiDict({'branch_row': '"1"', 'branch_page': '2'}), filters, parent), ('"1"', 2))
        parent = ['1'] * len(report.abc.HIERARCHIES['default'])
        self.assertEqual(report.parse_branch_page(MultiDict({'branch_row': '["1",null]'}), filters, parent), ('["1",null]', 1))

    def test_resource_limit_rejects_without_partial_totals(self):
        filters, settings, _ = request_settings()
        sales = [sales_row(filters), sales_row(filters, branch='2')]
        with patch.object(report, 'MAX_LEAVES', 1), self.assertRaises(report.abc.SourceDataError):
            report.build_report(sales, [], filters, settings)

    def test_branch_options_respect_bound_server_scope_and_owner_visibility(self):
        filters, settings, _ = request_settings(branch_id='1')
        filters['owner_visibility'] = {'columns': ['make_owner_emp_code'], 'employee_code': '11'}
        cur = MagicMock(); cur.fetchall.return_value = [{'value': '1', 'label': 'Shop 1'}]
        with patch.object(report.abc, 'validate_columns'):
            self.assertEqual(report.branch_options(cur, filters, settings), [{'value': '1', 'label': 'Shop 1'}])
        sql, params = cur.execute.call_args.args
        self.assertIn('"branch_id"::text = ANY(%s)', sql)
        self.assertIn(['1'], params)
        self.assertIn('make_owner_emp_code', sql)
        self.assertIn('11', params)


class StockReadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = Flask(__name__)
        cls.app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite://'
        db.init_app(cls.app)

    def test_real_stock_sql_includes_different_row_update_times_and_numeric_range(self):
        filters, settings, _ = request_settings(range_weight='1.0000')
        with self.app.app_context():
            ProvisionStockRawSnapshot.__table__.create(db.engine, checkfirst=True)
            db.session.query(ProvisionStockRawSnapshot).delete()
            for branch, timestamp in ((1, datetime(2026, 12, 1)), (2, datetime(2026, 12, 2))):
                db.session.add(ProvisionStockRawSnapshot(id=branch, branch_id=branch, branch_type='SHOP', location=f'Shop {branch}',
                    section='Ring', section_id=1, purity_id=1, range_weight=1, collection_id=1,
                    sub_section_id=1, type_id=1, wide_range_id=1, snapshot_date=timestamp,
                    in_shop_pcs=30, in_shop_wt=240, prov_pieces=50, prov_gr_wt=400))
            db.session.commit()
            stock, timestamp, error = report.fetch_stock(filters)
            self.assertIsNone(error)
            self.assertEqual(len(stock), 2)
            self.assertTrue(timestamp.startswith('2026-12-01'))
            filters['selections']['branch_id'] = ['2']
            stock, _, _ = report.fetch_stock(filters)
            self.assertEqual([r['branch_id'] for r in stock], ['2'])
            self.assertEqual(report.local_branch_options(filters), [{'value': '2', 'label': 'Shop 2'}])
            filters['selections']['branch_id'] = ['2.000']
            stock, _, _ = report.fetch_stock(filters)
            self.assertEqual([r['branch_id'] for r in stock], ['2'])

    def test_owner_stock_fails_closed_without_reading_database(self):
        filters, _, _ = request_settings()
        filters['owner_visibility'] = {'columns': ['make_owner_emp_code'], 'employee_code': '1'}
        with patch.object(report.db.session, 'execute') as query:
            rows, _, error = report.fetch_stock(filters)
            self.assertEqual(report.local_branch_options(filters), [])
        self.assertEqual(rows, [])
        self.assertIn('owner visibility', error)
        query.assert_not_called()

    def test_missing_stock_schema_returns_explicit_reason_without_aggregating(self):
        filters, _, _ = request_settings()
        with patch.object(report, 'db') as local:
            local.engine.dialect.name = 'sqlite'
            local.session.execute.return_value.keys.return_value = ['branch_id']
            rows, stamp, error = report.fetch_stock(filters)
        self.assertEqual(rows, [])
        self.assertIsNone(stamp)
        self.assertIn('in_shop_pcs', error)
        self.assertEqual(local.session.execute.call_count, 1)


class AuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.add_url_rule('/api/purchase-recommendation', view_func=routes.purchase_recommendation_data)
        self.app.add_url_rule('/api/purchase-recommendation/branches', view_func=routes.purchase_recommendation_branches)

    def test_requires_all_report_grants_before_reading_sources(self):
        role = SimpleNamespace(name='READER', permissions=[], menus=[])
        actor = SimpleNamespace(is_active=True, roles=[role], username='reader', is_admin=False, user_id='1')
        with patch('app.utils.decorators.verify_jwt_in_request'), patch('app.utils.decorators.get_jwt_identity', return_value='1'), \
             patch('app.extensions.db.session.get', return_value=actor), patch.object(report, 'fetch_sales') as read:
            client = self.app.test_client()
            for url in (routes.REPORT, '/sales-xyz-drilldown', routes.PURCHASE_PLAN):
                self.assertEqual(client.get('/api/purchase-recommendation').status_code, 403)
                self.assertEqual(client.get('/api/purchase-recommendation/branches').status_code, 403)
                role.menus.append(SimpleNamespace(url=url, permission_required=None))
            read.assert_not_called()
            self.assertEqual(client.post('/api/purchase-recommendation').status_code, 405)

    def test_missing_auth_is_rejected(self):
        self.assertEqual(self.app.test_client().get('/api/purchase-recommendation').status_code, 401)
        self.assertEqual(self.app.test_client().get('/api/purchase-recommendation/branches').status_code, 401)

    def test_options_clear_caller_selection_before_restoring_authorized_scope(self):
        app = Flask(__name__)
        function = routes.purchase_recommendation_branches
        while hasattr(function, '__wrapped__'):
            function = function.__wrapped__
        app.add_url_rule('/branches', view_func=function)

        def visibility(filters):
            self.assertNotIn('branch_id', filters['selections'])
            self.assertNotIn('branch_id', filters['all_selections'])
            filters['selections']['branch_id'] = ['1']

        def options(cur, filters, settings):
            self.assertEqual(filters['selections']['branch_id'], ['1'])
            return [{'value': '1', 'label': 'Allowed branch'}]

        with patch.object(routes, 'apply_visibility', side_effect=visibility), \
             patch.object(report.abc, 'source_cursor'), patch.object(report, 'branch_options', side_effect=options):
            response = app.test_client().get('/branches?branch_id_all=1&branch_id=999')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['data']['options'], [{'value': '1', 'label': 'Allowed branch'}])
        self.assertTrue(response.cache_control.no_store)

    def test_branch_scope_cannot_be_bypassed_by_all_selection(self):
        actor = SimpleNamespace(is_active=True, roles=[SimpleNamespace(name='SHOWROOM_MANAGER')], username='manager', is_admin=False, user_id='11')
        filters, _, _ = request_settings(branch_id_all='1', branch_id='2')
        with patch.object(routes, 'get_jwt_identity', return_value='1'), patch.object(routes.db.session, 'get', return_value=actor), \
             patch.object(routes, 'BranchAuthoritySnapshot') as model:
            query = model.query
            query.filter_by.return_value.all.return_value = [SimpleNamespace(branch_id=1), SimpleNamespace(branch_id=2)]
            routes.apply_visibility(filters)
        self.assertEqual(filters['selections']['branch_id'], ['1'])
        self.assertNotIn('branch_id', filters['all_selections'])

    def test_no_branch_authority_denies_all_and_invalid_employee_does_not_query(self):
        actor = SimpleNamespace(is_active=True, roles=[SimpleNamespace(name='SHOWROOM_MANAGER')], username='manager', is_admin=False, user_id=None)
        filters, _, _ = request_settings()
        with patch.object(routes, 'get_jwt_identity', return_value='1'), patch.object(routes.db.session, 'get', return_value=actor):
            routes.apply_visibility(filters)
        self.assertEqual(filters['selections']['branch_id'], ['__no_authorized_branches__'])

    def test_api_returns_provisional_data_and_no_store(self):
        app = Flask(__name__)
        unwrapped = routes.purchase_recommendation_data
        while hasattr(unwrapped, '__wrapped__'):
            unwrapped = unwrapped.__wrapped__
        app.add_url_rule('/report', view_func=unwrapped)
        filters, _, _ = request_settings(); sales = sales_row(filters)
        with patch.object(routes, 'apply_visibility'), patch.object(report.abc, 'source_cursor'), \
             patch.object(report, 'fetch_sales', return_value=[sales]), \
             patch.object(report, 'fetch_stock', return_value=([stock_row(sales)], '2026-12-11T10:00:00', None)):
            response = app.test_client().get('/report?start=2026-04-01&end=2026-06-29&lead_days=10&review_days=7&safety_days=5')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.cache_control.no_store)
        self.assertEqual(response.json['data']['total']['suggested_pieces'], 14)
        self.assertTrue(response.json['data']['total']['provisional'])

    def test_stock_read_failure_keeps_sales_but_never_fabricates_stock_or_quantity(self):
        from sqlalchemy.exc import SQLAlchemyError
        app = Flask(__name__)
        unwrapped = routes.purchase_recommendation_data
        while hasattr(unwrapped, '__wrapped__'):
            unwrapped = unwrapped.__wrapped__
        app.add_url_rule('/report', view_func=unwrapped)
        filters, _, _ = request_settings(); sales = sales_row(filters)
        with patch.object(routes, 'apply_visibility'), patch.object(report.abc, 'source_cursor'), \
             patch.object(report, 'fetch_sales', return_value=[sales]), \
             patch.object(report, 'fetch_stock', side_effect=SQLAlchemyError('fixture')), \
             patch.object(routes.db.session, 'rollback'), patch.object(app.logger, 'exception'):
            response = app.test_client().get('/report?start=2026-04-01&end=2026-06-29&lead_days=10&review_days=7&safety_days=5')
        self.assertEqual(response.status_code, 200)
        result = response.json['data']
        self.assertEqual(result['rows'][0]['pieces'], 180)
        self.assertIsNone(result['rows'][0]['available_pieces'])
        self.assertIsNone(result['total']['suggested_pieces'])
        self.assertTrue(any('Stock source unavailable' in warning for warning in result['warnings']))


class MenuTests(unittest.TestCase):
    def test_registration_is_idempotent_and_does_not_change_source_menus(self):
        spec = importlib.util.spec_from_file_location('purchase_menu', Path(__file__).parents[1] / 'scripts/add_purchase_recommendation_menu.py')
        script = importlib.util.module_from_spec(spec); spec.loader.exec_module(script)
        with patch.object(script, 'Menu') as menu_model, patch.object(script, 'Role') as role, \
             patch.object(script, 'RoleMenu') as grant, patch.object(script, 'db') as local, \
             patch.object(script, 'increment_rbac_version'):
            menu = menu_model.return_value
            menu_model.query.filter_by.return_value.first.side_effect = [None, SimpleNamespace(parent_id=7), menu]
            local.session.get.side_effect = [None, object()]
            script.seed_menu(); script.seed_menu()
            self.assertEqual(menu_model.call_count, 1)
            self.assertEqual(menu_model.call_args.kwargs['url'], '/purchase-recommendation')
            self.assertEqual(grant.call_count, 1)
            self.assertEqual(local.session.commit.call_count, 2)


if __name__ == '__main__':
    unittest.main()
