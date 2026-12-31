import json
import re
from datetime import date, datetime, timedelta
from io import BytesIO
from urllib.parse import parse_qsl
from zoneinfo import ZoneInfo

from flask import abort, current_app, make_response, render_template, request, send_file
from openpyxl import Workbook
from openpyxl.cell import Cell
from psycopg2 import Error
from werkzeug.datastructures import MultiDict

from app.dashboard import dashboard_bp
from app.services.customer_walkout import read_visits
from app.services.walkout_views import report_context, selection
from app.utils.decorators import require_report_access

REPORT = "/customer-walkout"


def database_diagnostic(exc):
    """Show the database message without SQL, stack frames or connection secrets."""
    message = exc.diag.message_primary or str(exc).strip()
    message = re.sub(r"(?i)(postgres(?:ql)?://)[^/\s]*@", r"\1[redacted]@", message)
    message = re.sub(r"(?i)\b(password|passfile|pwd|token|sslkey)\s*[:=].*", r"\1=[redacted]", message)
    code = f" [SQLSTATE {exc.pgcode}]" if exc.pgcode else ""
    return f"{type(exc).__name__}{code}: {message}"


def period(params):
    try:
        end = date.fromisoformat(params.get("end") or date.today().isoformat())
        start = date.fromisoformat(params.get("start") or (end - timedelta(days=29)).isoformat())
        if start.year < 1900 or not 0 <= (end - start).days < 366:
            abort(400)
        return start, end
    except (TypeError, ValueError, OverflowError):
        abort(400)


@dashboard_bp.route(REPORT)
@require_report_access(REPORT)
def customer_walkout():
    return render_walkouts(request.args, partial=False)


@dashboard_bp.route(REPORT + "/view", methods=["POST"])
@require_report_access(REPORT)
def walkout_view():
    return render_walkouts(request.form, partial=True)


def render_walkouts(params, partial):
    start, end = period(params)
    try:
        expanded = [json.loads(path) for path in params.getlist("expanded")]
    except ValueError:
        abort(400)
    error = None
    try:
        visits, snapshot = read_visits(start, end)
    except Error as exc:
        current_app.logger.exception("Walkout report query failed")
        visits, snapshot = [], ""
        error = database_diagnostic(exc)
    ist = ZoneInfo("Asia/Kolkata")
    latest = max((row.get("Updated at") for row in visits if row.get("Updated at")), default="")
    try:
        updated = datetime.fromisoformat(latest).astimezone(ist)
    except ValueError:
        updated = None
    context = report_context(visits, start, end, params, expanded, partial=partial)
    template = "partials/_view_customer_walkout.html" if partial else "customer_walkout.html"
    response = make_response(
        render_template(
            template,
            **context,
            snapshot=snapshot,
            start=start,
            end=end,
            error=error,
            unread_count=0,
            sync_time=updated.strftime("%d, %I:%M %p") if updated else "—",
            is_today=bool(updated and updated.date() == datetime.now(ist).date()),
        ),
        503 if error else 200,
    )
    response.headers["Cache-Control"] = "private, no-store"
    return response


@dashboard_bp.route(REPORT + "/export", methods=["POST"])
@require_report_access(REPORT)
def export_walkouts():
    data = request.get_json()
    if not isinstance(data, dict):
        abort(400)
    try:
        visits, snapshot = read_visits(*period(data))
    except Error:
        abort(503)
    if snapshot != data.get("snapshot"):
        abort(409)
    if "filters" in data:
        if not isinstance(data["filters"], str):
            abort(400)
        params = MultiDict(parse_qsl(data["filters"]))
        _, ids, *_ = selection(visits, *period(data), params)
    else:
        ids = data.get("ids")
    if (
        not isinstance(ids, list)
        or not ids
        or len(ids) > len(visits)
        or any(type(i) is not int or not 0 <= i < len(visits) for i in ids)
    ):
        abort(400)
    book = Workbook()
    sheet = book.active
    sheet.title = "Customer walkouts"
    sheet.append(list(visits[0]))
    for i in ids:
        values = []
        for value in visits[i].values():
            cell = Cell(sheet, value=value)
            if isinstance(value, str):
                cell.data_type = "s"
            values.append(cell)
        sheet.append(values)
    sheet.freeze_panes = "C2"
    sheet.auto_filter.ref = sheet.dimensions
    for column in sheet.columns:
        sheet.column_dimensions[column[0].column_letter].width = min(
            48, max(len(str(c.value)) for c in column) + 3
        )
    output = BytesIO()
    book.save(output)
    output.seek(0)
    response = send_file(output, as_attachment=True, download_name="customer-walkouts.xlsx")
    response.headers["Cache-Control"] = "private, no-store"
    return response
