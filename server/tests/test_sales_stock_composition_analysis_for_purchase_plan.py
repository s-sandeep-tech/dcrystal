"""Unit tests for Sales & Stock Composition Analysis for Purchase Plan."""
import unittest
from unittest.mock import patch, MagicMock
from datetime import date, datetime
from redis.exceptions import ConnectionError as RedisConnectionError
from decimal import Decimal
from pathlib import Path
from jinja2 import Environment, FileSystemLoader

from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token
from app.extensions import db
from app.models.auth import User
from app.models.core import Notification
from app.models.rbac import Role, Menu, Permission, UserRole, RoleMenu, RolePermission
from app.models import SalesStockCompositionAnalysisSnapshot as Snapshot
from app.models.snapshots import BranchAuthoritySnapshot
from app.dashboard import dashboard_bp
from app.services.sales_stock_composition_analysis_for_purchase_plan import (
    HIERARCHY,
    SORT_KEYS,
    purchase_plan_hierarchy,
    calculate_fy_factor,
    compute_ratio,
    compute_turn_ratio,
    sort_purchase_plan_rows,
    fetch_purchase_plan_composition_data,
    get_purchase_plan_options,
)


class PurchasePlanServiceTests(unittest.TestCase):
    def test_group_sales_and_full_active_weights_for_both_turns(self):
        app = Flask(__name__)
        app.config.update(TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite:///:memory:')
        db.init_app(app)
        with app.app_context():
            db.metadata.create_all(db.engine, tables=[Snapshot.__table__])
            for i, (bid, group, status, first, last, sales, stock) in enumerate([
                (126, 'BARODA', 'In Active', '04-01', '09-26', 38222.407, 9000),
                (879, 'BARODA', 'Active', '09-27', '12-22', 36580.526, 11926),
                (879, None, None, None, None, 0, 54224),
                (999, 'OTHER', 'Active', '04-01', '12-22', 500, 20),
            ], 1):
                db.session.add(Snapshot(id=i, branch_id=bid, location_group=group,
                    branch_status=status, division='Gold', section='CHAIN', classification='A',
                    min_trans_date=date.fromisoformat('2026-' + first) if first else None,
                    date=date.fromisoformat('2026-' + last) if last else None,
                    gross_weight=sales, provision_weight=stock, provision_qty=i, inshop_weight=1000))
            db.session.commit()
            expected = 74802.933 * 365 / 266 / 66150
            def report(**kwargs):
                return fetch_purchase_plan_composition_data(date(2026, 12, 22),
                    {'branch_id': ['879'], 'division': ['Gold']}, **kwargs)
            data = report()
            self.assertAlmostEqual(data['stats']['turn_weight'], expected)
            self.assertAlmostEqual(data['total']['sales_weight'], 36580.526)
            self.assertEqual(data['total']['provision_weight'], 66150)
            self.assertAlmostEqual(data['total']['shop_weight_turn'], 74802.933 * 365 / 266 / 2000)
            self.assertAlmostEqual(report(path=['CHAIN'])['rows'][0]['weight_turn'], expected)
            restricted = report(authorized_branch_ids=[879])
            self.assertAlmostEqual(restricted['total']['weight_turn'], 36580.526 * 365 / 87 / 66150)
            grouped = fetch_purchase_plan_composition_data(None, {'location_group': ['BARODA']})
            self.assertAlmostEqual(grouped['total']['weight_turn'], expected)
            self.assertEqual(grouped['total']['provision_weight'], grouped['stats']['provision_weight'])
            self.assertEqual(grouped['stats']['provision_weight'], 66150)
            self.assertEqual(grouped['total']['provision_qty'], 5)
            for result in (grouped, report(path=['CHAIN'])):
                row, = result['rows']
                self.assertEqual(row['provision_weight'], 66150)
                self.assertEqual(row['provision_qty'], 5)
                self.assertEqual(row['stock_composition'], 100)
            self.assertEqual(report(contributors=True)['stock']['net_weight'], 66150)
            self.assertEqual(report(path=['CHAIN'])['stats']['provision_weight'], 66150)
            inactive_only = fetch_purchase_plan_composition_data(None,
                {'location_group': ['BARODA']}, authorized_branch_ids=[126])
            self.assertEqual(inactive_only['stats']['provision_weight'], 0)
            self.assertEqual(inactive_only['total']['provision_weight'], 0)
            self.assertEqual(inactive_only['stats']['inshop_weight'], 0)
            self.assertEqual(grouped['stats']['inshop_weight'], 2000)
            db.session.add(Snapshot(id=5, branch_id=126, location_group='BARODA',
                branch_status='In Active', division='Gold', section='RING',
                date=date(2026, 9, 26), gross_weight=1000, provision_weight=0))
            db.session.commit()
            drill = report(path=['CHAIN'])
            self.assertAlmostEqual(drill['rows'][0]['weight_turn'], expected)
            self.assertAlmostEqual(drill['total']['weight_turn'], 75802.933 * 365 / 266 / 66150)

    def test_provision_includes_stock_only_sections_without_location_tags(self):
        app = Flask(__name__)
        app.config.update(TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite:///:memory:')
        db.init_app(app)
        with app.app_context():
            db.metadata.create_all(db.engine, tables=[Snapshot.__table__])
            db.session.add_all([
                Snapshot(id=1, branch_id=1, branch_status='Active', location_group='North',
                         date=date(2026, 9, 30), section='CHAIN', provision_weight=304, provision_qty=29),
                Snapshot(id=2, branch_id=1, section='RING', provision_weight=31993, provision_qty=178),
            ])
            db.session.commit()
            result = fetch_purchase_plan_composition_data(None, {'location_group': ['North']})
            rows = result['rows']
            self.assertEqual({r['label']: r['provision_weight'] for r in rows},
                             {'CHAIN': 304, 'RING': 31993})
            self.assertEqual(result['stats']['provision_weight'], 32297)
            self.assertEqual(sum(r['provision_qty'] for r in rows), 207)
            self.assertAlmostEqual(sum(r['stock_composition'] for r in rows), 100)

    def test_baroda_shop_turn_uses_active_branch_even_for_untagged_stock(self):
        app = Flask(__name__)
        app.config.update(TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite:///:memory:')
        db.init_app(app)
        with app.app_context():
            db.metadata.create_all(db.engine, tables=[Snapshot.__table__])
            for i, (bid, group, status, first, last, sales, shop) in enumerate([
                (126, 'BARODA', 'In Active', date(2026, 4, 1), date(2026, 9, 26), 38222, 0),
                (879, 'BARODA', 'Active', date(2026, 9, 27), date(2026, 12, 21), 36391, 7074),
                (879, None, None, None, None, 0, 43384),
            ], 1):
                db.session.add(Snapshot(id=i, branch_id=bid, location_group=group,
                    branch_status=status, division='Gold', section='CHAIN', classification='A',
                    min_trans_date=first, date=last, gross_weight=sales, inshop_weight=shop))
            db.session.commit()

            def report():
                return fetch_purchase_plan_composition_data(date(2026, 12, 21),
                    {'location_group': ['BARODA'], 'division': ['Gold']}, path=['CHAIN'])

            result = report()
            self.assertEqual(result['stats']['inshop_weight'], 50458)
            self.assertEqual(result['total']['inshop_weight'], 7074)
            for row in (result['stats'], result['total'], result['rows'][0]):
                self.assertAlmostEqual(row['shop_weight_turn'], 74613 * 365 / 265 / 50458)
                self.assertEqual(round(row['shop_weight_turn'], 2), 2.04)
            db.session.get(Snapshot, 3).inshop_weight = None
            db.session.commit()
            missing = report()['stats']
            self.assertIsNone(missing['inshop_weight'])
            self.assertIsNone(missing['shop_weight_turn'])

    def test_branch_filters_scope_sales_stock_factors_and_contributors(self):
        app = Flask(__name__)
        app.config.update(TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
                          SQLALCHEMY_TRACK_MODIFICATIONS=False)
        db.init_app(app)
        with app.app_context():
            db.metadata.create_all(db.engine, tables=[Snapshot.__table__])
            for i, (kind, status) in enumerate([
                    ('Retail', 'Active'), ('Retail', 'Closed'), ('Wholesale', 'Active'), (None, None)], 1):
                db.session.add(Snapshot(id=i, branch_id=i, branch_type=kind, branch_status=status,
                    location_group='North' if i == 1 else 'South' if i < 4 else None,
                    date=date(2026, 9, 30), section='CHAIN', classification='GENERIC',
                    gross_weight=100*i, provision_weight=20*i, inshop_weight=10*i))
            db.session.commit()
            options = get_purchase_plan_options()
            self.assertEqual(options['branch_types'], ['(Unspecified)', 'Retail', 'Wholesale'])
            self.assertEqual(options['branch_statuses'], ['(Unspecified)', 'Active', 'Closed'])
            self.assertEqual(options['location_groups'], ['(Unspecified)', 'North', 'South'])
            combined = fetch_purchase_plan_composition_data(date(2026, 9, 30),
                {'location_group': ['South'], 'branch_status': ['Active']})
            self.assertEqual(combined['total']['sales_weight'], 300)
            selection = {'location_group': ['North']}
            data = fetch_purchase_plan_composition_data(date(2026, 9, 30), selection)
            self.assertEqual(data['total']['sales_weight'], 100)
            self.assertEqual(data['total']['provision_weight'], 20)
            self.assertEqual(data['total']['inshop_weight'], 10)
            self.assertEqual(len(data['stats']['location_factors']), 1)
            drill = fetch_purchase_plan_composition_data(date(2026, 9, 30), selection, path=['CHAIN'])
            self.assertEqual(drill['total']['sales_weight'], 100)
            chart = fetch_purchase_plan_composition_data(date(2026, 9, 30), selection, contributors=True)
            self.assertEqual(chart['sales']['items'][0]['weight'], 100)
            self.assertEqual(chart['stock']['items'][0]['weight'], 20)
            multi = fetch_purchase_plan_composition_data(date(2026, 9, 30),
                {'branch_type': ['Retail', 'Wholesale'], 'branch_status': ['Active']})
            self.assertEqual(multi['total']['sales_weight'], 400)
            missing = fetch_purchase_plan_composition_data(date(2026, 9, 30),
                {'branch_type': ['(Unspecified)']})
            self.assertEqual(missing['total']['sales_weight'], 400)
            db.session.remove()

    def test_collection_and_weight_grouping_and_drilldowns(self):
        self.assertEqual(HIERARCHY, [
            'section', 'classification', 'make', 'collection',
            'wide_range', 'weight', 'purity',
        ])
        self.assertEqual(purchase_plan_hierarchy('collection'), ['collection', 'wide_range', 'weight', 'purity'])
        self.assertEqual(purchase_plan_hierarchy('weight'),
                         ['weight', 'purity'])
        app = Flask(__name__)
        app.config.update(TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
                          SQLALCHEMY_TRACK_MODIFICATIONS=False)
        db.init_app(app)
        with app.app_context():
            db.metadata.create_all(db.engine, tables=[Snapshot.__table__])
            for i, (group_weight, collection, purity, weight) in enumerate([
                    (Decimal('10'), 'COLLECTION X', '22', 100),
                    (Decimal('10'), 'COLLECTION Y', '18', 200),
                    (Decimal('20'), 'COLLECTION X', '18', 300)], 1):
                db.session.add(Snapshot(id=i, branch_id=1, branch_status="Active", date=date(2026, 9, 30),
                    weight=group_weight, master_collection='SAME MASTER', collection=collection, purity=purity,
                    gross_weight=weight, provision_weight=weight / 2,
                    pieces=Decimal(str(weight)) / 80, provision_qty=Decimal(str(weight)) / 40))
            db.session.commit()
            cases = [
                ('wide_range', ['(Unspecified)'], 'weight', {'10': 300, '20': 300}, True),
                ('collection', [], 'collection',
                 {'COLLECTION X': 400, 'COLLECTION Y': 200}, True),
                ('collection', ['COLLECTION X'], 'wide_range', {'(Unspecified)': 400}, True),
                ('collection', ['COLLECTION X', '(Unspecified)'], 'weight', {'10': 100, '20': 300}, True),
                ('collection', ['COLLECTION X', '(Unspecified)', '10'], 'purity', {'22': 100}, False),
                ('weight', [], 'weight',
                 {'10': 300, '20': 300}, True),
                ('weight', ['10'], 'purity', {'22': 100, '18': 200}, False),
                ('section', ['(Unspecified)'] * 3, 'collection',
                 {'COLLECTION X': 400, 'COLLECTION Y': 200}, True),
            ]
            for root, path, level, expected, can_expand in cases:
                with self.subTest(root=root, path=path):
                    result = fetch_purchase_plan_composition_data(
                        date(2026, 9, 30), {}, path=path, hierarchy_root=root)
                    self.assertEqual(result['level'], level)
                    self.assertEqual(result['can_expand'], can_expand)
                    self.assertEqual({r['label']: r['sales_pieces'] for r in result['rows']},
                                     {label: weight / 80 for label, weight in expected.items()})
                    self.assertEqual({r['label']: r['provision_qty'] for r in result['rows']},
                                     {label: weight / 40 for label, weight in expected.items()})
                    self.assertEqual(result['total']['sales_pieces'], 7.5)
                    self.assertEqual(result['total']['provision_qty'], 15)

                    self.assertEqual({r['label']: r['sales_weight'] for r in result['rows']}, expected)
                    self.assertEqual({r['label']: r['provision_weight'] for r in result['rows']},
                                     {label: weight / 2 for label, weight in expected.items()})
                    chart = fetch_purchase_plan_composition_data(
                        date(2026, 9, 30), {}, path=path, hierarchy_root=root, contributors=True)
                    self.assertEqual(chart['level'], level)
                    self.assertEqual({r['label']: r['weight'] for r in chart['sales']['items']}, expected)
                    self.assertEqual({r['label']: r['weight'] for r in chart['stock']['items']},
                                     {label: weight / 2 for label, weight in expected.items()})
            db.session.remove()

    def test_details_apply_filters_cutoff_returns_and_missing_sales_quantity(self):
        app = Flask(__name__)
        app.config.update(TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
                          SQLALCHEMY_TRACK_MODIFICATIONS=False)
        db.init_app(app)
        with app.app_context():
            db.metadata.create_all(db.engine, tables=[Snapshot.__table__])
            for i, (branch, dt, section, pieces, qty, weight) in enumerate([
                    (1, date(2026, 9, 30), 'CHAIN', Decimal('10.125'), Decimal('20.25'), 100),
                    (1, date(2026, 9, 30), 'CHAIN', Decimal('-1.25'), Decimal('-2.5'), -10),
                    (1, None, 'STOCK ONLY', None, Decimal('3.125'), 0),
                    (1, date(2026, 10, 1), 'FUTURE', 90, 90, 900),
                    (2, date(2026, 9, 30), 'OTHER BRANCH', 80, 80, 800)], 1):
                db.session.add(Snapshot(id=i, branch_id=branch, branch_status="Active", date=dt, section=section,
                    division='Gold', pieces=pieces, provision_qty=qty,
                    gross_weight=weight, provision_weight=weight / 2))
            db.session.commit()
            result = fetch_purchase_plan_composition_data(date(2026, 9, 30),
                {'branch_id': ['1'], 'division': ['GOLD']})
            rows = {r['label']: r for r in result['rows']}
            self.assertEqual(set(rows), {'CHAIN', 'STOCK ONLY'})
            self.assertEqual(rows['CHAIN']['sales_pieces'], 8.875)
            self.assertEqual(rows['CHAIN']['provision_qty'], 17.75)
            self.assertEqual(rows['CHAIN']['sales_weight'], 90)
            self.assertEqual(rows['CHAIN']['provision_weight'], 45)
            self.assertEqual(rows['STOCK ONLY']['sales_pieces'], 0)
            self.assertEqual(rows['STOCK ONLY']['provision_qty'], 3.125)
            self.assertEqual(result['total']['sales_pieces'], 8.875)
            self.assertEqual(result['total']['provision_qty'], 20.875)
            empty = fetch_purchase_plan_composition_data(date(2026, 9, 30), {'branch_id': ['999']})
            self.assertEqual(empty['total']['sales_pieces'], 0)
            self.assertEqual(empty['total']['provision_qty'], 0)
            db.session.add(Snapshot(id=6, branch_id=1, branch_status="Active", date=date(2026, 9, 30),
                                    section='CHAIN', pieces=None))
            db.session.commit()
            missing = fetch_purchase_plan_composition_data(date(2026, 9, 30), {'branch_id': ['1']})
            self.assertIsNone(missing['total']['sales_pieces'])
            self.assertIsNone(next(r for r in missing['rows'] if r['label'] == 'CHAIN')['sales_pieces'])
            db.session.remove()

    def test_fy_factor_calculation(self):
        # 183 days elapsed in FY
        factor, total_days, elapsed_days, fy_label = calculate_fy_factor(date(2026, 9, 30))
        self.assertEqual(total_days, 365)
        self.assertEqual(elapsed_days, 183)
        self.assertEqual(fy_label, 'FY 2026-27')
        self.assertAlmostEqual(factor, 365 / 183)

        # Annualisation stays on a 365-day basis even in a leap financial year.
        leap_factor, leap_days, leap_elapsed, _ = calculate_fy_factor(date(2024, 2, 29))
        self.assertEqual(leap_days, 366)
        self.assertAlmostEqual(leap_factor, 365 / leap_elapsed)

        # None date returns default 1.0
        f, t, e, lbl = calculate_fy_factor(None)
        self.assertEqual(f, 1.0)
        self.assertEqual(t, 365)
        self.assertEqual(e, 365)

    def test_compute_ratio_and_turn_ratio(self):
        self.assertAlmostEqual(compute_ratio(50, 200), 25.0)
        self.assertIsNone(compute_ratio(50, 0))
        self.assertIsNone(compute_ratio(None, 100))

        self.assertAlmostEqual(compute_turn_ratio(120, 30), 4.0)
        self.assertIsNone(compute_turn_ratio(120, 0))
        self.assertIsNone(compute_turn_ratio(None, 30))

    def test_sort_purchase_plan_rows(self):
        for key in SORT_KEYS[1:]:
            rows = [{'label': label, key: val} for label, val in [
                ('Z', None), ('B', 10), ('C', -2), ('A', 10), ('D', 0), ('E', 2)
            ]]
            with self.subTest(key=key):
                sorted_asc = sort_purchase_plan_rows(rows, sort_by=key, sort_order='asc')
                self.assertEqual([r['label'] for r in sorted_asc], ['C', 'D', 'E', 'A', 'B', 'Z'])

                sorted_desc = sort_purchase_plan_rows(rows, sort_by=key, sort_order='desc')
                self.assertEqual([r['label'] for r in sorted_desc], ['A', 'B', 'E', 'D', 'C', 'Z'])

        rows = [{'label': 'zebra'}, {'label': 'Alpha'}, {'label': 'beta'}]
        self.assertEqual([r['label'] for r in sort_purchase_plan_rows(rows)], ['Alpha', 'beta', 'zebra'])
        self.assertEqual([r['label'] for r in sort_purchase_plan_rows(rows, sort_order='desc')], ['zebra', 'beta', 'Alpha'])

    def test_contributors_returns_both_sales_and_stock(self):
        app = Flask(__name__)
        app.config.update(
            TESTING=True,
            SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
        )
        db.init_app(app)
        with app.app_context():
            db.metadata.create_all(db.engine, tables=[Snapshot.__table__])
            db.session.add_all([
                Snapshot(id=1, branch_id=1, branch_status="Active", date=date(2026, 9, 30), section='BANGLE',
                         classification='GENERIC', gross_weight=500, provision_weight=200),
                Snapshot(id=2, branch_id=1, branch_status="Active", date=date(2026, 9, 30), section='BANGLE',
                         classification='BRAND', gross_weight=300, provision_weight=400),
                Snapshot(id=3, branch_id=1, date=None, section='BANGLE',
                         classification='LIFESTYLE', gross_weight=0, provision_weight=600),
            ])
            db.session.commit()

            result = fetch_purchase_plan_composition_data(
                source_date=date(2026, 9, 30),
                selections={},
                path=['BANGLE'],
                contributors=True
            )

            self.assertEqual(result['level'], 'classification')
            alternate = fetch_purchase_plan_composition_data(
                date(2026, 9, 30), {}, hierarchy_root='classification')
            self.assertEqual(alternate['level'], 'classification')
            branch = fetch_purchase_plan_composition_data(
                date(2026, 9, 30), {}, path=['BRAND'], hierarchy_root='classification')
            self.assertEqual(branch['level'], 'make')
            # Check sales contributors
            self.assertIn('sales', result)
            self.assertEqual(result['sales']['items'][0]['label'], 'GENERIC')
            self.assertEqual(result['sales']['items'][0]['weight'], 500)
            self.assertEqual(result['sales']['items'][1]['label'], 'BRAND')
            self.assertEqual(result['sales']['items'][1]['weight'], 300)

            # Check stock contributors
            self.assertIn('stock', result)
            self.assertEqual(result['stock']['items'][0]['label'], 'LIFESTYLE')
            self.assertEqual(result['stock']['items'][0]['weight'], 600)
            self.assertEqual(result['stock']['items'][1]['label'], 'BRAND')
            self.assertEqual(result['stock']['items'][1]['weight'], 400)
            self.assertEqual(result['stock']['items'][2]['label'], 'GENERIC')
            self.assertEqual(result['stock']['items'][2]['weight'], 200)


class PurchasePlanSecurityAndRouteTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(
            TESTING=True,
            SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
            SECRET_KEY='test-only-session-key-with-32-characters',
            JWT_SECRET_KEY='test-only-jwt-key-with-32-characters'
        )
        db.init_app(self.app)
        JWTManager(self.app)
        self.app.register_blueprint(dashboard_bp)
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.metadata.create_all(db.engine, tables=[m.__table__ for m in
                              [User, Notification, Role, Menu, Permission, UserRole, RoleMenu, RolePermission, Snapshot]])
        self.role = Role(name='READER')
        self.user = User(user_id='EMP001', username='reader', email='reader@example.com',
                         password_hash='unused', is_active=True, roles=[self.role])
        db.session.add(self.user)
        db.session.commit()
        self.client = self.app.test_client()
        self.paths = [
            ('GET', '/api/sales-stock-composition-analysis-for-purchase-plan/contributors'),
            ('GET', '/partial/sales-stock-composition-analysis-for-purchase-plan'),
            ('GET', '/partial/sales-stock-composition-analysis-for-purchase-plan/branch'),
            ('GET', '/api/sales-stock-composition-analysis-for-purchase-plan/options'),
            ('POST', '/api/sales-stock-composition-analysis-for-purchase-plan/export'),
            ('POST', '/api/sync/sales-stock-composition-analysis-for-purchase-plan'),
        ]

    def tearDown(self):
        db.session.remove()
        self.ctx.pop()

    def headers(self):
        return {'Authorization': 'Bearer ' + create_access_token(identity=str(self.user.id))}

    def test_anonymous_cannot_access(self):
        for method, path in self.paths:
            with self.subTest(path=path):
                self.assertEqual(self.client.open(path, method=method).status_code, 401)
        response = self.client.get('/sales-stock-composition-analysis-for-purchase-plan')
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith('/login'))

    def test_unassigned_user_denied(self):
        for method, path in self.paths:
            with self.subTest(path=path):
                self.assertEqual(self.client.open(path, method=method, headers=self.headers()).status_code, 403)

    def test_assigned_reader_access(self):
        self.role.menus.append(Menu(title='Sales & Stock Composition Purchase Plan',
                                    url='/sales-stock-composition-analysis-for-purchase-plan'))
        db.session.commit()
        self.assertEqual(self.client.get('/api/sales-stock-composition-analysis-for-purchase-plan/options',
                                         headers=self.headers()).status_code, 200)

    def test_options_and_partial_endpoints(self):
        self.role.menus.append(Menu(title='Purchase Plan',
                                    url='/sales-stock-composition-analysis-for-purchase-plan'))
        db.session.commit()

        result = {'rows': [], 'stats': {}, 'total': None, 'items': []}
        for endpoint in [
            '/partial/sales-stock-composition-analysis-for-purchase-plan',
            '/partial/sales-stock-composition-analysis-for-purchase-plan/branch',
            '/api/sales-stock-composition-analysis-for-purchase-plan/contributors',
        ]:
            with self.subTest(endpoint=endpoint), patch(
                'app.dashboard.routes.sales_stock_composition_analysis_for_purchase_plan.render_template',
                return_value='report',
            ), patch(
                'app.dashboard.routes.sales_stock_composition_analysis_for_purchase_plan.fetch_purchase_plan_composition_data',
                return_value=result,
            ) as calculate:
                response = self.client.get(endpoint + '?date=2026-01-01', headers=self.headers())
                self.assertEqual(response.status_code, 200)
                self.assertEqual(calculate.call_args.args[0], date(2026, 1, 1))

    def test_sort_parameters_applied(self):
        self.role.menus.append(Menu(title='Purchase Plan',
                                    url='/sales-stock-composition-analysis-for-purchase-plan'))
        db.session.commit()
        for endpoint in [
            '/partial/sales-stock-composition-analysis-for-purchase-plan',
            '/partial/sales-stock-composition-analysis-for-purchase-plan/branch'
        ]:
            with self.subTest(endpoint=endpoint), patch(
                'app.dashboard.routes.sales_stock_composition_analysis_for_purchase_plan.render_template',
                return_value='report'
            ), patch(
                'app.dashboard.routes.sales_stock_composition_analysis_for_purchase_plan.fetch_purchase_plan_composition_data',
                return_value={'rows': []}
            ) as calculate:
                response = self.client.get(endpoint + '?sort_by=weight_turn&sort_order=desc', headers=self.headers())
                self.assertEqual(response.status_code, 200)
                self.assertEqual(calculate.call_args.kwargs['sort_by'], 'weight_turn')
                self.assertEqual(calculate.call_args.kwargs['sort_order'], 'desc')

    def test_main_report_cache_ttl_filters_refresh_and_redis_outage(self):
        self.role.menus.append(Menu(title='Purchase Plan',
                                    url='/sales-stock-composition-analysis-for-purchase-plan'))
        snapshot = Snapshot(id=1, date=date(2026, 10, 1), branch_id=1, division='Gold',
                            section='CHAIN', gross_weight=100, synced_at=datetime(2026, 10, 1))
        db.session.add(snapshot)
        db.session.commit()
        endpoint = '/partial/sales-stock-composition-analysis-for-purchase-plan'
        entries = {}
        with patch('app.services.purchase_plan_cache.redis_client') as redis, patch(
            'app.dashboard.routes.sales_stock_composition_analysis_for_purchase_plan.render_template',
            side_effect=lambda _, **ctx: str(ctx['stats']['sales_weight']),
        ):
            redis.get.side_effect = entries.get
            redis.setex.side_effect = lambda key, ttl, value: entries.update({key: value})
            self.assertEqual(self.client.get(endpoint + '?division=Gold', headers=self.headers()).text, '100.0')
            self.assertEqual(self.client.get(endpoint + '?division=Gold', headers=self.headers()).text, '100.0')
            self.assertEqual(redis.setex.call_count, 3)
            self.assertTrue(redis.setex.call_args.args[0].startswith('purchase-plan:main:v9:'))
            self.assertEqual(redis.setex.call_args.args[1], 10800)
            self.assertEqual(self.client.get(endpoint + '?division=Silver', headers=self.headers()).text, '0.0')

            snapshot.gross_weight = 200
            snapshot.synced_at = datetime(2026, 10, 1, 1)
            db.session.commit()
            self.assertEqual(self.client.get(endpoint + '?division=Gold', headers=self.headers()).text, '200.0')
            self.assertEqual(redis.setex.call_count, 8)

            redis.get.side_effect = RedisConnectionError('offline')
            self.assertEqual(self.client.get(endpoint + '?division=Gold', headers=self.headers()).text, '200.0')

    def test_branch_and_contributors_cache_values_paths_and_sync_refresh(self):
        self.app.jinja_loader = FileSystemLoader(Path(__file__).resolve().parents[1] / 'app/templates')
        from tests.test_purchase_plan_performance import MemoryRedis
        from app.services import purchase_plan_cache as cache
        self.role.menus.append(Menu(title='Purchase Plan',
                                    url='/sales-stock-composition-analysis-for-purchase-plan'))
        snapshot = Snapshot(id=1, branch_id=1, section='CHAIN', classification='PLAIN',
                            date=date(2026, 9, 30), gross_weight=123.456,
                            pieces=1.25, provision_weight=25, inshop_weight=10,
                            synced_at=datetime(2026, 10, 1))
        db.session.add(snapshot)
        db.session.commit()
        branch = '/partial/sales-stock-composition-analysis-for-purchase-plan/branch'
        chart = '/api/sales-stock-composition-analysis-for-purchase-plan/contributors'
        with patch.object(cache, 'redis_client', MemoryRedis()):
            for endpoint in (branch, chart):
                with self.subTest(endpoint=endpoint):
                    kwargs = {'query_string': {'path': '["CHAIN"]'}, 'headers': self.headers()}
                    first = self.client.get(endpoint, **kwargs)
                    with patch(
                        'app.dashboard.routes.sales_stock_composition_analysis_for_purchase_plan.fetch_purchase_plan_composition_data',
                        side_effect=AssertionError('Cached request recalculated'),
                    ):
                        repeated = self.client.get(endpoint, **kwargs)
                    self.assertEqual(first.data, repeated.data)
                    other_path = self.client.get(endpoint, query_string={'path': '["OTHER"]'},
                                                 headers=self.headers())
                    self.assertNotEqual(first.data, other_path.data)
                    snapshot.gross_weight += 100
                    snapshot.synced_at = snapshot.synced_at.replace(hour=snapshot.synced_at.hour + 1)
                    db.session.commit()
                    refreshed = self.client.get(endpoint, **kwargs)
                    self.assertNotEqual(first.data, refreshed.data)

    def test_division_make_purity_filters_passed_to_service(self):
        self.role.menus.append(Menu(title='Purchase Plan',
                                    url='/sales-stock-composition-analysis-for-purchase-plan'))
        db.session.commit()
        with patch(
            'app.dashboard.routes.sales_stock_composition_analysis_for_purchase_plan.render_template',
            return_value='report'
        ), patch(
            'app.dashboard.routes.sales_stock_composition_analysis_for_purchase_plan.fetch_purchase_plan_composition_data',
            return_value={'rows': []}
        ) as calculate:
            response = self.client.get(
                '/partial/sales-stock-composition-analysis-for-purchase-plan?division=GOLD&make=CALCUTTA&purity=22.0',
                headers=self.headers()
            )
            self.assertEqual(response.status_code, 200)
            selections = calculate.call_args.args[1]
            self.assertEqual(selections.get('division'), ['GOLD'])
            self.assertEqual(selections.get('make'), ['CALCUTTA'])
            self.assertEqual(selections.get('purity'), ['22.0'])

    def test_page_renders_with_filter_options_on_initial_load(self):
        self.role.menus.append(Menu(title='Purchase Plan',
                                    url='/sales-stock-composition-analysis-for-purchase-plan'))
        db.session.commit()
        with patch(
            'app.dashboard.routes.sales_stock_composition_analysis_for_purchase_plan.render_template',
            return_value='rendered_page'
        ) as render_mock, patch(
            'app.dashboard.routes.sales_stock_composition_analysis_for_purchase_plan.get_purchase_plan_options',
            return_value={'dates': ['2026-10-30'], 'locations': [], 'divisions': ['Gold'], 'sections': [], 'classifications': [], 'makes': [], 'purities': []}
        ) as options_mock:
            response = self.client.get('/sales-stock-composition-analysis-for-purchase-plan', headers=self.headers())
            self.assertEqual(response.status_code, 200)
            options_mock.assert_called_once()
            call_kwargs = render_mock.call_args.kwargs
            self.assertIn('filter_options', call_kwargs)
            self.assertEqual(call_kwargs['filter_options']['divisions'], ['Gold'])
            # Rows must be empty so heavy data calculation only occurs post-load via AJAX
            self.assertEqual(call_kwargs['rows'], [])

    def test_admin_sync_role(self):
        for role in ['ADMIN', 'DATA_SYNC_USER']:
            self.role.name = role
            db.session.commit()
            with patch('app.utils.sync_manager.sync_sales_stock_composition_analysis_data',
                       return_value={'status': 'queued'}) as enqueue:
                response = self.client.post('/api/sync/sales-stock-composition-analysis-for-purchase-plan', headers=self.headers())
                self.assertEqual(response.status_code, 200)
                enqueue.assert_called_once_with('EMP001')


class TemplateRenderingTests(unittest.TestCase):
    def setUp(self):
        templates_dir = Path(__file__).resolve().parents[1] / 'app/templates'
        self.env = Environment(loader=FileSystemLoader(templates_dir), autoescape=True)

    def test_partial_table_contains_only_requested_columns(self):
        tmpl = self.env.get_template('partials/_view_sales_stock_composition_analysis_for_purchase_plan.html')
        rows = [{
            'label': 'GOLD',
            'provision_qty': 120.125, 'provision_weight': 1234.567,
            'sales_pieces': 85, 'sales_weight': 987.654,
            'sales_composition': 55.25,
            'stock_composition': 45.10,
            'weight_turn': 3.45,
            'shop_weight_turn': 6.9,
            'includes_projection': False,
        }]
        total = {
            'provision_qty': 120.125, 'provision_weight': 1234.567,
            'sales_pieces': 85, 'sales_weight': 987.654,
            'sales_composition': 100.0,
            'stock_composition': 100.0,
            'weight_turn': 3.45,
            'shop_weight_turn': 6.9,
            'includes_projection': False,
        }
        html = ' '.join(tmpl.render(rows=rows, total=total, stats={}, can_expand=True,
                                    hierarchy=HIERARCHY, hierarchy_root='make').split())

        # Check requested columns are present
        self.assertIn('Product Hierarchy', html)
        self.assertNotIn("setPurchasePlanHierarchy('master_collection')", html)
        self.assertIn('aria-pressed="true" onclick="setPurchasePlanHierarchy(\'make\')"', html)
        self.assertIn('aria-pressed="false" onclick="setPurchasePlanHierarchy(\'section\')"', html)
        self.assertLess(html.index("setPurchasePlanHierarchy('section')"), html.index("setPurchasePlanHierarchy('make')"))
        for parent, child in zip(HIERARCHY, HIERARCHY[1:]):
            self.assertLess(html.index(f"setPurchasePlanHierarchy('{parent}')"),
                            html.index(f"setPurchasePlanHierarchy('{child}')"))
        self.assertIn('Sales Comp. %', html)
        self.assertIn('Stock Comp. %', html)
        self.assertIn('Stock Turn in Weight (times)', html)
        self.assertIn('Stock Turn in Weight (based on shopweight, times)', html)
        self.assertIn('block text-[8px] font-normal normal-case',html)
        self.assertIn('(based on shopweight, times)',html)
        self.assertIn('(based on prov. weight, times)',html)
        self.assertIn('Annualised Sales Weight divided by Provision Weight (provision_weight)',html)
        self.assertIn('Annualised Sales Weight divided by Shop Weight (inshop_weight)',html)
        self.assertEqual(html.count('>6.90</td>'),2)
        self.assertNotIn('Stock Turn in Weight %', html)

        # Check removed columns are NOT present
        self.assertNotIn('Stock Turn in Value', html)
        self.assertNotIn('TSK %', html)

        # Verify values rendered
        self.assertIn('55.25%', html)
        self.assertIn('45.10%', html)
        self.assertIn('>3.45</td>', html)
        self.assertNotIn('3.45 times', html)
        self.assertNotIn('3.45%', html)
        self.assertIn('GOLD', html)
        self.assertIn('Grand Total', html)
        self.assertIn('Provision (kG)', html)
        self.assertNotIn('Wt (kg):', html)
        self.assertNotIn('Wt (g):', html)
        self.assertIn('Sales (KG)', html)
        self.assertEqual(html.count('1.235'), 2)
        self.assertEqual(html.count('0.988'), 2)
        self.assertEqual(html.count('120.125'), 2)
        self.assertEqual(html.count('<td '), 14)
        self.assertIn('openPurchasePlanChart', html)

    def test_branch_template_renders_seven_columns(self):
        tmpl = self.env.get_template('partials/_view_sales_stock_composition_analysis_for_purchase_plan_branch.html')
        rows = [{
            'label': 'CHAINS',
            'provision_qty': 12.5, 'provision_weight': 123.456,
            'sales_pieces': 0, 'sales_weight': -10.125,
            'sales_composition': 20.0,
            'stock_composition': 15.0,
            'weight_turn': 2.1,
            'shop_weight_turn': 4.2,
            'includes_projection': False,
        }]
        html = tmpl.render(rows=rows, parent_path=['GOLD'], can_expand=True)

        self.assertIn('CHAINS', html)
        self.assertIn('0.123', html)
        self.assertIn('-0.010', html)
        self.assertIn('12.5', html)
        rows[0]['sales_pieces'] = None
        self.assertIn('N/A', tmpl.render(rows=rows, parent_path=['GOLD'], can_expand=True))
        self.assertIn('20.00%', html)
        self.assertIn('15.00%', html)
        self.assertIn('>2.10</td>', html)
        self.assertNotIn('2.10 times', html)
        self.assertIn('>4.20</td>',html)
        self.assertNotIn('2.10%', html)
        # Hierarchy, two details columns, composition percentages, and stock turns.
        self.assertEqual(html.count('<td '), 7)
        self.assertIn('openPurchasePlanChart', html)
        rows[0]['includes_projection'] = True
        projected = tmpl.render(rows=rows, parent_path=['GOLD'], can_expand=True)
        self.assertEqual(projected.count('text-red-600 dark:text-red-300'), 2)
        self.assertNotIn('>Projected FY</span>', projected)
        self.assertNotIn('NA-B', projected)

    def test_main_template_contains_division_make_purity_filters(self):
        with open(Path(__file__).resolve().parents[1] / 'app/templates/sales_stock_composition_analysis_for_purchase_plan.html') as f:
            content = f.read()
        self.assertIn('id="purchase-plan-filter-division"', content)
        self.assertIn('Shop Weight (kg)', content)
        self.assertLess(content.index('id="stat-provision-weight"'),content.index('id="stat-shop-weight"'))
        self.assertLess(content.index('id="stat-shop-weight"'),content.index('id="stat-turn-weight"'))
        self.assertLess(content.index('id="stat-turn-weight"'),content.index('id="stat-shop-turn-weight"'))
        self.assertIn('Stock Turn (Shop Wt, times)',content)
        self.assertIn('All Divisions', content)
        self.assertIn('id="purchase-plan-filter-make-container"', content)
        self.assertIn('id="purchase-plan-filter-purity-container"', content)
        self.assertIn('id="purchase-plan-filter-options-data"', content)

    def test_showroom_manager_branch_authority_filtering(self):
        app = Flask(__name__)
        app.config.update(
            TESTING=True,
            SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
            SECRET_KEY='test-only-session-key-with-32-characters',
            JWT_SECRET_KEY='test-only-jwt-key-with-32-characters',
        )
        db.init_app(app)
        JWTManager(app)
        app.register_blueprint(dashboard_bp)
        app.jinja_loader = FileSystemLoader(Path(__file__).resolve().parents[1] / 'app/templates')

        with app.app_context():
            db.metadata.create_all(
                db.engine,
                tables=[m.__table__ for m in (
                    User, Notification, Role, Menu, Permission, UserRole,
                    RoleMenu, RolePermission, Snapshot, BranchAuthoritySnapshot,
                )],
            )
            sm_role = Role(name='SHOWROOM_MANAGER')
            admin_role = Role(name='ADMIN')
            menu = Menu(title='Purchase Plan', url='/sales-stock-composition-analysis-for-purchase-plan')
            sm_role.menus.append(menu)
            admin_role.menus.append(menu)

            sm_user = User(user_id='1001', username='sm_user', email='sm@example.com',
                           password_hash='unused', is_active=True, roles=[sm_role])
            empty_sm = User(user_id='1002', username='empty_sm', email='empty_sm@example.com',
                            password_hash='unused', is_active=True, roles=[sm_role])
            admin_sm = User(user_id='1003', username='admin_sm', email='admin_sm@example.com',
                            password_hash='unused', is_active=True, roles=[sm_role, admin_role])
            db.session.add_all([sm_user, empty_sm, admin_sm])
            db.session.add(BranchAuthoritySnapshot(emp_code=1001, branch_id=10))
            db.session.add_all([
                Snapshot(id=1, branch_id=10, location_name='Branch 10', division='Gold',
                         section='CHAIN', classification='PLAIN', date=date(2026, 9, 30),
                         gross_weight=100, provision_weight=20, inshop_weight=10),
                Snapshot(id=2, branch_id=20, location_name='Branch 20', division='Silver',
                         section='BANGLE', classification='CASTING', date=date(2026, 9, 30),
                         gross_weight=300, provision_weight=60, inshop_weight=30),
            ])
            db.session.commit()

            client = app.test_client()
            sm_headers = {'Authorization': 'Bearer ' + create_access_token(identity=str(sm_user.id))}
            empty_headers = {'Authorization': 'Bearer ' + create_access_token(identity=str(empty_sm.id))}
            admin_headers = {'Authorization': 'Bearer ' + create_access_token(identity=str(admin_sm.id))}

            with patch('app.services.purchase_plan_cache.redis_client') as redis:
                redis.get.return_value = None
                redis.set.return_value = False

                with client.session_transaction() as sess:
                    sess['roles'] = ['SHOWROOM_MANAGER']
                    sess['user_id'] = '1001'

                opts = client.get('/api/sales-stock-composition-analysis-for-purchase-plan/options', headers=sm_headers).get_json()
                self.assertEqual([loc['value'] for loc in opts['locations']], ['10'])
                self.assertEqual(opts['sections'], ['CHAIN'])

                contrib = client.get('/api/sales-stock-composition-analysis-for-purchase-plan/contributors', headers=sm_headers).get_json()
                self.assertEqual([i['label'] for i in contrib['sales']['items']], ['CHAIN'])
                self.assertEqual(contrib['sales']['items'][0]['weight'], 100.0)

                # Passing unauthorized branch_id must fail closed to 0
                bypass = client.get('/api/sales-stock-composition-analysis-for-purchase-plan/contributors?branch_id=20', headers=sm_headers).get_json()
                self.assertEqual(bypass['sales']['items'], [])

                # SHOWROOM_MANAGER with no BranchAuthoritySnapshot mapping fails closed
                with client.session_transaction() as sess:
                    sess['roles'] = ['SHOWROOM_MANAGER']
                    sess['user_id'] = '1002'

                empty_opts = client.get('/api/sales-stock-composition-analysis-for-purchase-plan/options', headers=empty_headers).get_json()
                self.assertEqual(empty_opts['locations'], [])
                empty_contrib = client.get('/api/sales-stock-composition-analysis-for-purchase-plan/contributors', headers=empty_headers).get_json()
                self.assertEqual(empty_contrib['sales']['items'], [])

                # ADMIN + SHOWROOM_MANAGER remains unrestricted
                with client.session_transaction() as sess:
                    sess['roles'] = ['SHOWROOM_MANAGER', 'ADMIN']
                    sess['user_id'] = '1003'

                admin_opts = client.get('/api/sales-stock-composition-analysis-for-purchase-plan/options', headers=admin_headers).get_json()
                self.assertEqual(sorted(loc['value'] for loc in admin_opts['locations']), ['10', '20'])

                # The token's login must override the stale ADMIN session above.
                from io import BytesIO
                from openpyxl import load_workbook
                from scripts import add_sales_stock_composition_purchase_plan_menu as setup
                with patch.object(setup, 'create_app', return_value=app), patch.object(setup, 'increment_rbac_version'):
                    setup.add_menu()
                    setup.add_menu()
                bh = Role.query.filter_by(name='BUSINESS_HEAD').one()
                self.assertEqual([m.url for m in bh.menus], [menu.url])
                sm_user.roles = [bh]
                db.session.commit()
                api = '/api' + menu.url
                with patch('app.utils.sync_tasks.get_external_db_connection') as connect:
                    cursor = connect.return_value.cursor.return_value.__enter__.return_value
                    cursor.fetchall.return_value = [(10,), (10,)]
                    opts = client.get(api + '/options', headers=sm_headers).get_json()
                    self.assertEqual([loc['value'] for loc in opts['locations']], ['10'])
                    self.assertEqual(cursor.execute.call_args.args[1], ('1001',))
                    connect.return_value.close.assert_called_once()
                    result = client.get(api + '/contributors?branch_id=20', headers=sm_headers)
                    self.assertEqual(result.get_json()['sales']['items'], [])
                    with patch('app.utils.decorators.get_user_permissions', return_value={'report.export'}):
                        result = client.post(api + '/export', headers=sm_headers,
                                             json={'filters': {'branch_id': ['10', '20']}})
                        self.assertEqual(result.status_code, 200)
                        rows = list(load_workbook(BytesIO(result.data)).active.values)
                        self.assertEqual([row[0] for row in rows[1:]], ['CHAIN', 'Total'])
                        self.assertEqual(rows[-1][1], 100)
                    cursor.fetchall.return_value = [(10,), (20,)]
                    self.assertEqual(len(client.get(api + '/options', headers=sm_headers).get_json()['locations']), 2)
                    cursor.fetchall.return_value = []
                    self.assertEqual(client.get(api + '/options', headers=sm_headers).get_json()['locations'], [])
                    connect.side_effect = RuntimeError('offline')
                    self.assertEqual(client.get(api + '/options', headers=sm_headers).status_code, 503)

            db.session.remove()


if __name__ == '__main__':
    unittest.main()
