from datetime import datetime

from app.extensions import db


class UserSidebarPreference(db.Model):
    __tablename__ = 'user_sidebar_preferences'

    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), primary_key=True)
    # No row means legacy defaults; an empty list means no report shortcuts.
    report_ids = db.Column(db.JSON, nullable=False)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
