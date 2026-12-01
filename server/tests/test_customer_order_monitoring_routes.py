import unittest
from datetime import datetime, timedelta
from unittest.mock import patch
from flask import Flask, session
from flask_jwt_extended import JWTManager, create_access_token
from app.extensions import db
from app.models.customer_order_analysis import CustomerOrderAnalysisSnapshot as Snapshot
from app.models.snapshots import BranchAuthoritySnapshot
from app.dashboard.routes.customer_order_monitoring import (
    customer_order_monitoring_data, customer_order_monitoring_export,
)


class MonitoringRouteTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__, template_folder='../app/templates')
        self.app.config.update(TESTING=True, SECRET_KEY='test-secret-key-at-least-32-chars',
                               JWT_SECRET_KEY='test-jwt-secret-key-at-least-32-chars',
                               SQLALCHEMY_DATABASE_URI='sqlite:///:memory:')
        db.init_app(self.app)
        JWTManager(self.app)
        self.ctx = self.app.app_context()
        self.ctx.push()
        Snapshot.__table__.create(db.engine)
        BranchAuthoritySnapshot.__table__.create(db.engine)
        self.app.add_url_rule('/api/monitor', view_func=customer_order_monitoring_data)
        self.app.add_url_rule('/api/monitor/export', view_func=customer_order_monitoring_export)
        self.client = self.app.test_client()
        self.headers = {'Authorization': 'Bearer ' + create_access_token(identity='1')}
        for i in range(1, 4):
            db.session.add(Snapshot(id=i, request_no=f'R{i}', sooc=f'S{i}', branch_id=i,
                location=f'Branch {i}', bh_emp_code=str(i), party_name=f'Supplier {i}', party_code=f'Code {i}',
                order_status='Legacy status', combine_order_status='Delivered to shop', total_pending_pcs=i, total_pending_wt=i * 10,
                customer_delivery_pending_pcs=i, expected_delivery_date=datetime.now() - timedelta(days=3)))
        db.session.add(BranchAuthoritySnapshot(branch_id=2, emp_code=1235))
        db.session.commit()

    def tearDown(self):
        db.session.remove()
        self.ctx.pop()

    def login(self, roles, user_id='1'):
        with self.client.session_transaction() as s:
            s['user_id'] = user_id
            s['roles'] = roles

    def test_auth_required_even_for_admin_role_without_identity(self):
        self.assertEqual(self.client.get('/api/monitor').status_code, 401)
        self.assertEqual(self.client.get('/api/monitor', headers=self.headers).status_code, 401)

    def test_checker_all_rows_without_supplier_masking(self):
        for role in ('CUSTOMER OREDR CHECKER', 'CUSTOMER_OREDR_CHECKER'):
            for other_roles in ([], ['BUSINESS_HEAD', 'SHOWROOM_MANAGER', 'MANAGER_KMU']):
                with self.subTest(role=role, other_roles=other_roles):
                    self.login([role, *other_roles], 'unmapped')
                    data = self.client.get('/api/monitor', headers=self.headers).get_json()
                    self.assertEqual(data['total'], 3)
                    self.assertEqual(data['stats']['pieces'], 6)
                    self.assertEqual(data['options']['location'], ['Branch 1', 'Branch 2', 'Branch 3'])
                    self.assertIn('Supplier 1', data['html'])
                    self.assertIn('Supplier 3', data['html'])
                    self.assertNotIn('XXX', data['html'])

    def test_underscore_checker_keeps_selected_filters_and_can_export_all_rows(self):
        self.login(['CUSTOMER_OREDR_CHECKER', 'SHOWROOM_MANAGER'], 'unmapped')
        data = self.client.get('/api/monitor?location=Branch+2', headers=self.headers).get_json()
        self.assertEqual(data['total'], 1)
        self.assertEqual(data['stats']['pieces'], 2)
        with patch('app.utils.decorators.get_user_permissions', return_value={'report.export'}):
            exported = self.client.get('/api/monitor/export', headers=self.headers)
        self.assertEqual(exported.status_code, 200)
        for supplier in ('Supplier 1', 'Supplier 2', 'Supplier 3'):
            self.assertIn(supplier, exported.text)
        self.assertNotIn('XXX', exported.text)

    def test_underscore_checker_still_requires_export_permission(self):
        self.login(['CUSTOMER_OREDR_CHECKER'], 'unmapped')
        with patch('app.utils.decorators.get_user_permissions', return_value=set()):
            self.assertEqual(self.client.get('/api/monitor/export', headers=self.headers).status_code, 403)

    def test_admin_all_rows_and_filters(self):
        self.login(['ADMIN'])
        data = self.client.get('/api/monitor', headers=self.headers).get_json()
        self.assertEqual(data['stats']['pieces'], 6)
        data = self.client.get('/api/monitor?location=Branch+2', headers=self.headers).get_json()
        self.assertEqual(data['total'], 1)
        self.assertEqual(data['stats']['pieces'], 2)

    def test_business_head_scope_and_masking(self):
        self.login(['BUSINESS_HEAD'], '2')
        data = self.client.get('/api/monitor', headers=self.headers).get_json()
        self.assertEqual(data['total'], 1)
        self.assertEqual(data['options']['location'], ['Branch 2'])
        self.assertNotIn('Supplier 2', data['html'])
        self.assertNotIn('Code 2', data['html'])
        self.assertIn('XXX', data['html'])

    def test_support_head_matches_manager_2_for_rows_options_and_export(self):
        results = []
        for role in ('MANAGER_2', 'SUPPORT_HEAD'):
            self.login([role], 'unmapped')
            data = self.client.get('/api/monitor', headers=self.headers).get_json()
            self.assertEqual(data['total'], 3)
            self.assertEqual(data['stats']['pieces'], 6)
            self.assertIn('Supplier 1', data['html'])
            self.assertIn('Supplier 3', data['html'])
            with patch('app.utils.decorators.get_user_permissions', return_value={'report.export'}):
                exported = self.client.get('/api/monitor/export', headers=self.headers)
            self.assertEqual(exported.status_code, 200)
            results.append((data, exported.text))
        self.assertEqual(results[0], results[1])

    def test_support_head_still_requires_export_permission(self):
        self.login(['SUPPORT_HEAD'])
        with patch('app.utils.decorators.get_user_permissions', return_value=set()):
            self.assertEqual(self.client.get('/api/monitor/export', headers=self.headers).status_code, 403)

    def test_support_head_does_not_bypass_shared_customer_order_visibility(self):
        from app.dashboard.routes.customer_order_analysis import apply_visibility_filter
        with self.app.test_request_context('/'), patch(
            'app.dashboard.routes.customer_order_analysis.get_owner_names_by_emp_code', return_value=((), ())
        ):
            session['user_id'] = 'unmapped'
            session['roles'] = ['SUPPORT_HEAD']
            self.assertEqual(apply_visibility_filter(Snapshot.query).count(), 0)

    def test_showroom_scope_and_no_mapping(self):
        self.login(['SHOWROOM_MANAGER'], '1235')
        data = self.client.get('/api/monitor', headers=self.headers).get_json()
        self.assertEqual(data['total'], 1)
        self.assertNotIn('Supplier', data['html'].split('<tbody>')[1])
        self.login(['SHOWROOM_MANAGER'], '999')
        data = self.client.get('/api/monitor', headers=self.headers).get_json()
        self.assertEqual(data['total'], 0)

    def test_export_permission_and_masking(self):
        self.login(['BUSINESS_HEAD'], '2')
        with patch('app.utils.decorators.get_user_permissions', return_value={'report.export'}):
            response = self.client.get('/api/monitor/export', headers=self.headers)
            self.assertEqual(response.status_code, 200)
            self.assertIn('XXX', response.text)
            self.assertNotIn('Supplier 2', response.text)
            self.assertNotIn('Branch 1', response.text)

    def test_conflicting_sooc_stops_aggregation(self):
        self.login(['ADMIN'])
        db.session.add(Snapshot(request_no='Other', sooc='S1'))
        db.session.commit()
        self.assertEqual(self.client.get('/api/monitor', headers=self.headers).status_code, 409)

    def test_cancelled_duplicate_does_not_conflict_with_active_sooc(self):
        self.login(['ADMIN'])
        db.session.add(Snapshot(request_no='Cancelled-only request', sooc='S1',
            combine_order_status=' Cancelled/rejected BY party ', location='Cancelled-only location',
            total_pending_pcs=999, total_pending_wt=999, process_pending_pcs=999))
        db.session.commit()
        response = self.client.get('/api/monitor', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data['total'], 3)
        self.assertEqual(data['stats']['pieces'], 6)
        self.assertEqual(data['stats']['orders'], 3)
        self.assertNotIn('Cancelled-only location', data['options']['location'])
        self.assertNotIn('Cancelled-only request', data['html'])
        self.assertNotIn(' Cancelled/rejected BY party ', data['options']['combine_order_status'])
        self.assertTrue(any('1 cancelled/rejected by party row excluded' in note for note in data['warnings']))
        with patch('app.utils.decorators.get_user_permissions', return_value={'report.export'}):
            export = self.client.get('/api/monitor/export', headers=self.headers)
        self.assertEqual(export.status_code, 200)
        self.assertNotIn('Cancelled-only request', export.text)
        self.assertIn('R1', export.text)
        self.assertEqual(Snapshot.query.count(), 4)

    def test_conflicting_cancelled_rows_are_both_excluded(self):
        self.login(['ADMIN'])
        for request_no in ('Cancelled A', 'Cancelled B'):
            db.session.add(Snapshot(request_no=request_no, sooc='CANCELLED-SOOC',
                combine_order_status='Cancelled/rejected by party', total_pending_pcs=999))
        db.session.commit()
        response = self.client.get('/api/monitor', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data['total'], 3)
        self.assertEqual(data['stats']['items'], 3)
        self.assertEqual(data['stats']['pieces'], 6)
        self.assertTrue(any('2 cancelled/rejected by party rows excluded' in note for note in data['warnings']))
        self.assertEqual(Snapshot.query.count(), 5)

    def test_cancelled_exclusion_count_obeys_user_visibility(self):
        self.login(['BUSINESS_HEAD'], '2')
        db.session.add_all([
            Snapshot(sooc='S1', bh_emp_code='1', combine_order_status='Cancelled/rejected by party'),
            Snapshot(sooc='S2', bh_emp_code='2', combine_order_status='Cancelled/rejected by party'),
        ])
        db.session.commit()
        response = self.client.get('/api/monitor', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data['total'], 1)
        self.assertEqual(data['stats']['pieces'], 2)
        self.assertTrue(any('1 cancelled/rejected by party row excluded' in note for note in data['warnings']))

    def test_combined_status_options_display_and_export(self):
        self.login(['ADMIN'])
        data = self.client.get('/api/monitor?combine_order_status=Delivered+to+shop', headers=self.headers).get_json()
        self.assertEqual(data['total'], 3)
        self.assertEqual(data['options']['combine_order_status'], ['Delivered to shop'])
        self.assertNotIn('order_status', data['options'])
        self.assertIn('data-sort="combine_order_status"', data['html'])
        self.assertNotIn('Legacy status', data['html'])
        with patch('app.utils.decorators.get_user_permissions', return_value={'report.export'}):
            response = self.client.get('/api/monitor/export', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertIn('Delivered to shop', response.text)
        self.assertNotIn('Legacy status', response.text)
