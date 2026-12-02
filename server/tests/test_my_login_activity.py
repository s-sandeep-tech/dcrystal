"""Current-user login activity must never expose another account's logs."""
import unittest
from datetime import datetime, timedelta

from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token
from app.api.auth import auth_bp
from app.extensions import db
from app.models import User, LoginAttemptLog


class MyLoginActivityTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
                               JWT_SECRET_KEY='test-only-signing-secret-with-32-characters')
        db.init_app(self.app)
        JWTManager(self.app)
        self.app.register_blueprint(auth_bp, url_prefix='/api/auth')
        self.ctx = self.app.app_context()
        self.ctx.push()
        self.tables = [User.__table__, LoginAttemptLog.__table__]
        db.metadata.create_all(db.engine, tables=self.tables)
        self.user = User(user_id='EMP1', username='Reader', email='reader@example.com', password_hash='unused')
        other = User(user_id='EMP2', username='Other', email='other@example.com', password_hash='unused')
        db.session.add_all([self.user, other])
        db.session.flush()
        now = datetime.utcnow()
        for i in range(12):
            db.session.add(LoginAttemptLog(user_id='EMP1', username_submitted='EMP1', ip_address='127.0.0.1',
                status='success' if i % 2 else 'failure', timestamp=now - timedelta(minutes=i)))
        # Even a conflicting submitted username must not override the log's account ID.
        db.session.add(LoginAttemptLog(user_id='EMP2', username_submitted='EMP1', ip_address='other-private-ip', status='failure'))
        db.session.commit()
        self.headers = {'Authorization': 'Bearer ' + create_access_token(identity=str(self.user.id))}
        self.client = self.app.test_client()

    def tearDown(self):
        db.session.remove()
        db.metadata.drop_all(db.engine, tables=self.tables)
        self.ctx.pop()

    def test_requires_authentication(self):
        self.assertEqual(self.client.get('/api/auth/my-login-activity').status_code, 401)

    def test_identity_filter_cannot_be_overridden_and_results_paginate(self):
        response = self.client.get('/api/auth/my-login-activity?user_id=EMP2&username=Other&per_page=500', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        data = response.get_json()
        self.assertEqual(data['current_session']['user_id'], 'EMP1')
        self.assertEqual(data['current_session']['username'], 'Reader')
        self.assertTrue(data['current_session']['login_at'].endswith('Z'))
        self.assertEqual(data['total'], 12)
        self.assertEqual(len(data['logs']), 10)
        self.assertNotIn('other-private-ip', response.get_data(as_text=True))
        self.assertEqual(data['logs'], sorted(data['logs'], key=lambda log: log['timestamp'], reverse=True))
        second = self.client.get('/api/auth/my-login-activity?page=2', headers=self.headers).get_json()
        self.assertEqual(len(second['logs']), 2)

    def test_empty_history_and_invalid_page(self):
        LoginAttemptLog.query.filter_by(user_id='EMP1').delete()
        db.session.commit()
        data = self.client.get('/api/auth/my-login-activity?page=-2', headers=self.headers).get_json()
        self.assertEqual(data['logs'], [])
        self.assertEqual(data['total'], 0)
        self.assertEqual(data['page'], 1)

    def test_disabled_user_is_rejected(self):
        self.user.is_active = False
        db.session.commit()
        self.assertEqual(self.client.get('/api/auth/my-login-activity', headers=self.headers).status_code, 401)


if __name__ == '__main__':
    unittest.main()
