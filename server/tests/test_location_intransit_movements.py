import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

from flask import Flask, render_template
from flask_jwt_extended import JWTManager, create_access_token

from app.dashboard import dashboard_bp
from app.dashboard.routes import location_physical_stock_status as report
from app.extensions import db
from app.models.auth import User
from app.models.rbac import Role, Menu, Permission, UserRole, RoleMenu, RolePermission
from app.models.snapshots import ProvisionStockRawSnapshot as Stock, BranchAuthoritySnapshot as Authority


class IntransitMovementTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__, template_folder=str(Path(report.__file__).resolve().parents[2] / 'templates'))
        self.app.config.update(TESTING=True, SECRET_KEY='test', SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
                               JWT_SECRET_KEY='test-only-jwt-key-with-at-least-32-characters')
        db.init_app(self.app)
        JWTManager(self.app)
        self.app.register_blueprint(dashboard_bp)
        self.context = self.app.app_context()
        self.context.push()
        db.metadata.create_all(db.engine, tables=[m.__table__ for m in [Stock, Authority, User, Role, Menu, Permission, UserRole, RoleMenu, RolePermission]])
        db.session.add_all([
            Stock(id=1, branch_id=10, location='Allowed', branch_type='SHOP', state='KERALA',
                  business_head_emp_code='123', section_id=4, prov_type='Regular'),
            Stock(id=2, branch_id=20, location='Other', branch_type='FRANCHISE_SHOP', state='TN',
                  business_head_emp_code='456', section_id=5),
        ])
        db.session.commit()

    def tearDown(self):
        db.session.remove()
        db.engine.dispose()
        self.context.pop()

    def request(self, args='', roles=None, user_id='123'):
        with self.app.test_request_context('/?branch_id=10&' + args):
            return report._get_location_intransit_movements(roles or {'ADMIN'}, user_id)

    def test_endpoint_requires_authentication(self):
        response = self.app.test_client().get('/api/location-physical-stock-status/intransit-movements?branch_id=10')
        self.assertEqual(response.status_code, 401)

    def test_unassigned_reader_denied_and_assigned_reader_branch_grants_apply(self):
        role = Role(name='SHOWROOM_MANAGER')
        user = User(user_id='123', username='reader', email='reader@example.com',
                    password_hash='unused', is_active=True, roles=[role])
        db.session.add(user)
        db.session.commit()
        headers = {'Authorization': 'Bearer ' + create_access_token(identity=str(user.id))}
        client = self.app.test_client()
        with patch.object(report, 'get_external_db_connection') as connect:
            response = client.get('/api/location-physical-stock-status/intransit-movements?branch_id=10', headers=headers)
            self.assertEqual(response.status_code, 403)
            role.menus.append(Menu(title='Physical stock', url='/location-physical-stock-status'))
            db.session.commit()
            response = client.get('/api/location-physical-stock-status/intransit-movements?branch_id=10', headers=headers)
            self.assertEqual(response.status_code, 403)
            connect.assert_not_called()
        with patch.object(report, '_get_location_intransit_movements', return_value='allowed') as load:
            response = client.get('/api/location-physical-stock-status/intransit-movements?branch_id=10', headers=headers)
            self.assertEqual(response.status_code, 200)
            load.assert_called_once_with({'SHOWROOM_MANAGER'}, '123')

    def test_denied_branches_never_contact_external_database(self):
        with patch.object(report, 'get_external_db_connection') as connect:
            for args, roles, employee in [('', {'SHOWROOM_MANAGER'}, '123'),
                                          ('', {'BUSINESS_HEAD'}, '456'),
                                          ('', {'BUSINESS_HEAD'}, None),
                                          ('', {'FRANCHISE_INDIA_HEAD'}, '123'),
                                          ('state=TN', {'ADMIN'}, '123'),
                                          ('location=Other', {'ADMIN'}, '123')]:
                with self.subTest(args=args, roles=roles):
                    _, status = self.request(args, roles, employee)
                    self.assertEqual(status, 403)
            connect.assert_not_called()

    def test_valid_business_head_and_franchise_branch_scope(self):
        self.assertIsNotNone(report.movement_branch_scope(10, {}, {'BUSINESS_HEAD'}, '123').first())
        self.assertIsNotNone(report.movement_branch_scope(20, {}, {'FRANCHISE_INDIA_HEAD'}, '123').first())
        db.session.add(Authority(emp_code=123, branch_id=10))
        db.session.commit()
        self.assertIsNotNone(report.movement_branch_scope(10, {}, {'SHOWROOM_MANAGER'}, '123').first())
        self.assertIsNone(report.movement_branch_scope(20, {}, {'SHOWROOM_MANAGER'}, '123').first())

    def test_parameterized_product_filters_and_literal_barcode_search(self):
        scope = report.movement_branch_scope(10, {}, {'ADMIN'}, '123')
        sql, params = report.movement_source_filters(10, {
            'division': 'Gold,Silver', 'group': 'Gold Ring', 'purity': '22,18',
            'classification': "O'Brien", 'collection': 'A,B',
            'section_id': '4,5', 'search': 'ABC_%!'}, scope)
        self.assertIn('s.branch_id = %(branch_id)s', sql)
        self.assertNotIn("O'Brien", sql)
        self.assertEqual(params['division'], ['GOLD', 'SILVER'])
        self.assertEqual(params['purity'], [Decimal('22'), Decimal('18')])
        self.assertEqual(params['section_id'], [4, 5])
        self.assertEqual(params['search'], '%ABC!_!%!!%')
        self.assertIn('s."group"', sql)
        self.assertIn('s."collection"', sql)
        for purity in ['NaN', 'Infinity', 'invalid']:
            with self.assertRaises(ValueError):
                report.movement_source_filters(10, {'purity': purity}, scope)

    def test_provision_filters_match_local_product_identities_without_duplication(self):
        scope = report.movement_branch_scope(10, {}, {'ADMIN'}, '123')
        sql, params = report.movement_source_filters(10, {'prov_type': 'Regular'}, scope)
        self.assertIn('EXISTS', sql)
        self.assertIn('IS NOT DISTINCT FROM', sql)
        self.assertIn('"section_id": 4', params['stock_scope'])
        self.assertNotIn('"section_id": 5', params['stock_scope'])
        _, params = report.movement_source_filters(10, {'prov_type': 'Unknown'}, scope)
        self.assertEqual(params['stock_scope'], '[]')

    def test_totals_pagination_query_and_connection_cleanup(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = {'total_records': 101, 'total_gross_wt': Decimal('123.456')}
        cursor.fetchall.return_value = []
        with patch.object(report, 'get_external_db_connection', return_value=connection), \
             patch.object(report, 'render_template', side_effect=lambda template, **kwargs: kwargs):
            result = self.request('page=2&division=Gold')
        self.assertEqual(result['page'], 2)
        self.assertEqual(result['total_pages'], 3)
        self.assertEqual(result['totals']['total_records'], 101)
        self.assertEqual(result['totals']['total_gross_wt'], Decimal('123.456'))
        count_call, rows_call = cursor.execute.call_args_list[1:]
        self.assertIn('SUM(s.gross_wt)', count_call.args[0])
        self.assertIn('ext_view.vw_intransit_stock_movement', rows_call.args[0])
        self.assertEqual(rows_call.args[1]['branch_id'], 10)
        self.assertEqual(rows_call.args[1]['offset'], 50)
        self.assertEqual(rows_call.args[1]['limit'], 50)
        connection.set_session.assert_called_once_with(readonly=True, isolation_level='REPEATABLE READ')
        connection.close.assert_called_once()

    def test_database_error_has_retry_and_closes_connection(self):
        connection = MagicMock()
        connection.cursor.return_value.__enter__.side_effect = RuntimeError('Unavailable')
        with patch.object(report, 'get_external_db_connection', return_value=connection), \
             patch.object(report.logger, 'exception'):
            html, status = self.request()
        self.assertEqual(status, 503)
        self.assertIn('data-movement-retry', html)
        connection.close.assert_called_once()

    def test_icon_only_on_location_row_with_known_branch(self):
        template = self.app.jinja_env.get_template('partials/_view_location_physical_stock_status.html')
        with self.app.test_request_context('/'):
            html = str(template.module.render_row('Allowed', 1, 2, 0, 0, 0, 0, movement_branch_id=10))
            self.assertIn('data-branch-id="10"', html)
            self.assertIn('openStockMovementModal(this)', html)
            self.assertIn('event.stopPropagation()', html)
            self.assertNotIn('data-stock-movement', str(template.module.render_row('Total', 1, 2, 0, 0, 0, 0)))

    def test_modal_data_escapes_text_and_preserves_unknown_boolean(self):
        row = dict(barcode_no='<script>bad()</script>', branch_name='Allowed', delivery_ro_name=None,
                   invoice_ro_name=None, division='Gold', group='Ring', classification=None,
                   sub_classification=None, make=None, master_collection=None, collection=None,
                   section=None, type=None, purity=22, gross_wt=Decimal('1.2'), is_muziris_barcode=None)
        with self.app.test_request_context('/'):
            html = render_template('partials/_view_location_intransit_movements.html', rows=[row],
                                   totals={'total_records': 1, 'total_gross_wt': Decimal('1.2')},
                                   page=1, per_page=50, total_pages=1)
        self.assertIn('Unknown', html)
        self.assertIn('1.200', html)
        self.assertIn('&lt;script&gt;', html)
        self.assertNotIn('<script>bad()', html)


if __name__ == '__main__':
    unittest.main()
