from app.extensions import db
from app.models.preferences import UserGeneralPreference
from app.utils.report_catalog import accessible_reports

DEFAULTS = dict(appearance='system', table_density='comfortable', landing_page='/', default_zoom=100)
ZOOM_LEVELS = (75, 90, 100, 110, 125, 150)


def general_preferences(user, reports=None):
    if user is None:
        return dict(DEFAULTS)
    preference = db.session.get(UserGeneralPreference, user.id)
    values = {key: getattr(preference, key) for key in DEFAULTS} if preference else dict(DEFAULTS)
    if values['landing_page'] != '/':
        reports = accessible_reports(user) if reports is None else reports
        if values['landing_page'] not in {report['href'] for report in reports}:
            values['landing_page'] = '/'
    return values
