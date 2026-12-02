"""General preferences are validated and scoped to the authenticated account."""
import unittest
from unittest.mock import patch
from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token
from app.api.auth import auth_bp
from app.extensions import db, limiter
from app.models import User, UserGeneralPreference
from app.services.user_preferences import DEFAULTS, general_preferences


class GeneralPreferencesTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(TESTING=True, SECRET_KEY='preferences-test-session-key-at-least-32',
            JWT_SECRET_KEY='preferences-test-jwt-key-at-least-32',
            SQLALCHEMY_DATABASE_URI='sqlite:///:memory:', RATELIMIT_ENABLED=False)
        db.init_app(self.app)
        JWTManager(self.app)
        limiter.init_app(self.app)
        self.app.register_blueprint(auth_bp, url_prefix='/api/auth')
        self.ctx = self.app.app_context()
        self.ctx.push()
        self.tables = [User.__table__, UserGeneralPreference.__table__]
        db.metadata.create_all(db.engine, tables=self.tables)
        self.user = User(user_id='EMP1', username='Reader', email='reader@example.com', password_hash='unused')
        self.other = User(user_id='EMP2', username='Other', email='other@example.com', password_hash='unused')
        db.session.add_all([self.user, self.other])
        db.session.commit()
        self.headers = {'Authorization': 'Bearer ' + create_access_token(identity=str(self.user.id))}
        self.other_headers = {'Authorization': 'Bearer ' + create_access_token(identity=str(self.other.id))}
        self.client = self.app.test_client()
        self.catalog_patch = patch('app.utils.report_catalog.accessible_reports', return_value=[{'id':'stock', 'title':'Stock','href':'/stock'}])
        self.catalog_patch.start()
        self.values = dict(appearance='dark', table_density='compact', landing_page='/stock', default_zoom=125)

    def tearDown(self):
        self.catalog_patch.stop()
        db.session.remove()
        db.metadata.drop_all(db.engine, tables=self.tables)
        self.ctx.pop()

    def request(self, method='GET', data=None, headers=None, suffix=''):
        return self.client.open('/api/auth/me/general-preferences' + suffix,
            method=method, json=data, headers=self.headers if headers is None else headers)

    def test_authentication_defaults_and_no_store(self):
        self.assertEqual(self.request(headers={}).status_code, 401)
        response = self.request()
        self.assertEqual(response.get_json()['preferences'], DEFAULTS)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')

    def test_save_persist_isolate_and_reset(self):
        self.assertEqual(self.request('PUT', self.values).get_json()['preferences'], self.values)
        # New request/client, and malicious user_id parameters, cannot switch the owner.
        self.assertEqual(self.request(suffix='?user_id=EMP2').get_json()['preferences'], self.values)
        self.assertEqual(self.request(headers=self.other_headers).get_json()['preferences'], DEFAULTS)
        self.assertEqual(self.request('PUT', self.values, headers=self.other_headers).status_code, 200)
        self.assertEqual(self.request('DELETE').get_json()['preferences'], DEFAULTS)
        self.assertEqual(self.request(headers=self.other_headers).get_json()['preferences'], self.values)

    def test_reject_invalid_values_and_owner_injection(self):
        for key, value in [('appearance','invalid'), ('table_density','tiny'), ('default_zoom',True),
                           ('default_zoom',99), ('landing_page',[]), ('user_id',self.other.id)]:
            values = dict(self.values, **{key:value})
            with self.subTest(key=key, value=value):
                self.assertEqual(self.request('PUT', values).status_code, 400)
        for target in ['https://example.com', '//example.com', '/admin', '/stock?user_id=EMP2']:
            self.assertEqual(self.request('PUT', dict(self.values, landing_page=target)).status_code, 403)
        self.assertIsNone(db.session.get(UserGeneralPreference, self.user.id))

    def test_stale_landing_page_falls_back_to_dashboard(self):
        self.request('PUT', self.values)
        with patch('app.utils.report_catalog.accessible_reports', return_value=[]):
            self.assertEqual(self.request().get_json()['preferences']['landing_page'], '/')
        self.assertEqual(general_preferences(self.user, reports=[])['landing_page'], '/')

    def test_login_uses_validated_landing_page_and_keeps_force_reset(self):
        self.request('PUT', self.values)
        with patch.object(User, 'check_password', return_value=True), \
             patch('app.utils.access_policy.effective_roles', return_value=set()), \
             patch('app.services.user_preferences.accessible_reports', return_value=[{'href':'/stock'}]), \
             patch.object(User, 'to_dict', return_value={'user_id':'EMP1'}), \
             patch('app.api.auth.auth_service.handle_successful_login'):
            response = self.client.post('/api/auth/login', json={'user_id':'EMP1','password':'test'})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()['landing_page'], '/stock')
            self.user.must_reset_password = True
            db.session.commit()
            response = self.client.post('/api/auth/login', json={'user_id':'EMP1','password':'test'})
            self.assertTrue(response.get_json()['force_reset'])


if __name__ == '__main__':
    unittest.main()
