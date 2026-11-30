import json
from functools import lru_cache
from pathlib import Path

from app.utils.access_policy import expanded_report_menu_access


@lru_cache(maxsize=1)
def report_catalog():
    """Single catalog for the report directory, customization, and sidebar icons."""
    path = Path(__file__).resolve().parents[1] / 'data' / 'report_menu.json'
    return json.loads(path.read_text(encoding='utf-8'))


def accessible_reports(user):
    access = expanded_report_menu_access(user)
    allowed = set(access['urls'])
    return [dict(report, category=category['title'])
            for category in report_catalog() for report in category['reports']
            if access['all_reports'] or report['href'] in allowed]


def personal_sidebar(user, default_menus):
    from app.extensions import db
    from app.models.sidebar import UserSidebarPreference
    preference = db.session.get(UserSidebarPreference, user.id)
    if preference is None:
        return default_menus
    reports = {report['id']: report for report in accessible_reports(user)}
    return [dict(id=report_id, title=reports[report_id]['title'],
                 url=reports[report_id]['href'], icon=reports[report_id]['icon'], children=[])
            for report_id in preference.report_ids if report_id in reports]
