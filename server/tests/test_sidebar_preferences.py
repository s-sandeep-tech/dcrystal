import unittest
from unittest.mock import patch

from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token

from app.api.auth import auth_bp
from app.extensions import db
from app.models.auth import User
from app.models.rbac import Menu, Permission, Role, RoleMenu, RolePermission, UserRole
from app.models.sidebar import UserSidebarPreference
from app.utils.report_catalog import report_catalog


class SidebarPreferencesTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(TESTING=True, JWT_SECRET_KEY='sidebar-test-secret-at-least-32-characters',
                               SQLALCHEMY_DATABASE_URI='sqlite:///:memory:')
        db.init_app(self.app)
        JWTManager(self.app)
        self.app.register_blueprint(auth_bp, url_prefix='/api/auth')
        self.app.add_url_rule('/customerorderfulfilmentsummary', endpoint='fulfilment', view_func=lambda: '')
        self.app.add_url_rule('/customer-order-fulfilment-summary', endpoint='fulfilment')
        self.context = self.app.app_context()
        self.context.push()
        db.metadata.create_all(db.engine, tables=[model.__table__ for model in [
            User, Role, Permission, Menu, UserRole, RoleMenu, RolePermission, UserSidebarPreference]])
        self.role = Role(name='READER')
        self.role.menus = [Menu(title='Order', url='/orderstatus'),
                           Menu(title='Delay', url='/orderdelaytracking')]
        self.user = User(user_id='reader', username='reader', email='reader@example.com',
                         password_hash='unused', roles=[self.role])
        self.other = User(user_id='other', username='other', email='other@example.com', password_hash='unused')
        db.session.add_all([self.user, self.other])
        db.session.commit()
        self.token = create_access_token(identity=str(self.user.id))
        self.other_token = create_access_token(identity=str(self.other.id))
        self.client = self.app.test_client()
        self.defaults = [{'id': 5, 'url': '/', 'title': 'Home', 'icon': 'home', 'children': []}]
        self.menu_patch = patch('app.api.auth.build_menu_tree', return_value=self.defaults)
        self.menu_patch.start()
        self.perm_patch = patch('app.api.auth.get_user_permissions', return_value={'READER'})
        self.perm_patch.start()
        self.addCleanup(self.perm_patch.stop)
        self.addCleanup(self.menu_patch.stop)

    def tearDown(self):
        db.session.remove()
        self.context.pop()

    def request(self, method='GET', data=None, token=None, path='/api/auth/me/sidebar-preferences'):
        return self.client.open(path, method=method, json=data,
                                headers={'Authorization': f'Bearer {token or self.token}'})

    def test_defaults_until_first_save_and_empty_selection_is_explicit(self):
        data = self.request().get_json()
        self.assertIsNone(data['report_ids'])
        self.assertEqual(data['sidebar_menus'], self.defaults)
        self.assertEqual({report['id'] for report in data['reports']}, {'order-status', 'order-delay'})
        self.assertEqual(self.request('PUT', {'report_ids': []}).get_json()['sidebar_menus'], [])
        self.assertEqual(self.request(path='/api/auth/me/menus').get_json()['sidebar_menus'], [])

    def test_order_and_icons_persist_across_clients_and_sessions(self):
        ids = ['order-delay', 'order-status']
        self.assertEqual(self.request('PUT', {'report_ids': ids}).status_code, 200)
        db.session.remove()
        response = self.request(path='/api/auth/me/menus')
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        menus = response.get_json()['sidebar_menus']
        self.assertEqual([menu['id'] for menu in menus], ids)
        self.assertEqual([menu['icon'] for menu in menus], ['timer', 'query_stats'])
        self.assertEqual([menu['url'] for menu in menus], ['/orderdelaytracking', '/orderstatus'])

    def test_preferences_are_scoped_to_authenticated_user(self):
        self.request('PUT', {'report_ids': ['order-status']})
        self.assertIsNone(self.request(token=self.other_token).get_json()['report_ids'])
        self.request('PUT', {'report_ids': []}, token=self.other_token)
        self.assertEqual(self.request().get_json()['report_ids'], ['order-status'])
        self.assertEqual(self.request('PUT', {'report_ids': [], 'user_id': self.other.id}).status_code, 400)

    def test_revoked_access_removed_despite_stale_menu_cache(self):
        self.request('PUT', {'report_ids': ['order-status', 'order-delay']})
        self.role.menus = [menu for menu in self.role.menus if menu.url != '/orderstatus']
        db.session.commit()
        self.assertEqual(self.request().get_json()['report_ids'], ['order-delay'])
        menus = self.request(path='/api/auth/me/menus').get_json()['sidebar_menus']
        self.assertEqual([menu['id'] for menu in menus], ['order-delay'])
        self.assertEqual(self.request('PUT', {'report_ids': ['order-status']}).status_code, 403)

    def test_permission_required_and_aliases_match_directory(self):
        self.role.menus.extend([
            Menu(title='Fulfilment', url='/customer-order-fulfilment-summary/?page=1'),
            Menu(title='Sales', url='/sales-tsk-analyse', permission_required='sales.view')])
        db.session.commit()
        ids = {report['id'] for report in self.request().get_json()['reports']}
        self.assertIn('customer-order-fulfilment-summary', ids)
        self.assertNotIn('sales-tsk-analyse', ids)
        self.role.permissions.append(Permission(name='sales.view'))
        db.session.commit()
        self.assertEqual(self.request('PUT', {'report_ids': ['sales-tsk-analyse']}).status_code, 200)

    def test_reset_restores_defaults_and_does_not_touch_other_accounts(self):
        self.request('PUT', {'report_ids': ['order-status']})
        self.request('PUT', {'report_ids': []}, token=self.other_token)
        data = self.request('DELETE').get_json()
        self.assertIsNone(data['report_ids'])
        self.assertEqual(data['sidebar_menus'], self.defaults)
        self.assertIsNone(db.session.get(UserSidebarPreference, self.user.id))
        self.assertIsNotNone(db.session.get(UserSidebarPreference, self.other.id))
        self.assertEqual(self.request('DELETE').status_code, 200)

    def test_invalid_payloads_do_not_replace_saved_preferences(self):
        self.request('PUT', {'report_ids': ['order-status']})
        for payload in [None, [], {}, {'report_ids': None}, {'report_ids': 'order-status'},
                        {'report_ids': [{}]}, {'report_ids': ['order-status', 'order-status']}]:
            with self.subTest(payload=payload):
                self.assertEqual(self.request('PUT', payload).status_code, 400)
        self.assertEqual(self.request('PUT', {'report_ids': ['unknown']}).status_code, 403)
        self.assertEqual(self.request().get_json()['report_ids'], ['order-status'])

    def test_admin_catalog_contains_every_report(self):
        self.role.name = 'SUPER_ADMIN'
        db.session.commit()
        reports = self.request().get_json()['reports']
        self.assertEqual(len(reports), sum(len(category['reports']) for category in report_catalog()))
        self.assertEqual(len({report['id'] for report in reports}), len(reports))

    def test_unauthenticated_and_inactive_users_cannot_read_or_write(self):
        for method in ['GET', 'PUT', 'DELETE']:
            self.assertEqual(self.client.open('/api/auth/me/sidebar-preferences', method=method).status_code, 401)
        self.user.is_active = False
        db.session.commit()
        self.assertEqual(self.request().status_code, 401)
        self.assertEqual(self.request('PUT', {'report_ids': []}).status_code, 401)
        self.assertEqual(self.request(path='/api/auth/me/menus').status_code, 401)



if __name__ == '__main__':
    unittest.main()
