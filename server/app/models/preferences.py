from datetime import datetime
from app.extensions import db


class UserGeneralPreference(db.Model):
    __tablename__ = 'user_general_preferences'

    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), primary_key=True)
    appearance = db.Column(db.String(10), nullable=False, default='system')
    table_density = db.Column(db.String(12), nullable=False, default='comfortable')
    landing_page = db.Column(db.String(200), nullable=False, default='/')
    default_zoom = db.Column(db.Integer, nullable=False, default=100)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
