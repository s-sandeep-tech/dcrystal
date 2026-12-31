"""Read the existing Google Sheets replica. One dated submission is one visit."""
import hashlib
import json
import re
from contextlib import closing, contextmanager
from datetime import datetime, timedelta

from psycopg2.extras import RealDictCursor


@contextmanager
def source_cursor():
    from app.utils.sync_tasks import get_kjch_db_external_connection

    with closing(get_kjch_db_external_connection()) as conn:
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute("SET LOCAL statement_timeout = 30000")
            yield cursor


FIELDS = {
    "timestamp": "Timestamp", "date": "Date", "state": "State",
    "business_head": "Business head", "shop_name": "Shop",
    "attended_sales_staff_employee_code": "Sales staff",
    "front_area_floor_hostess_employee_code": "Floor hostess",
    "customer_name": "Customer", "contact_number": "Contact",
    "division": "Division", "purity": "Purity", "make": "Make",
    "collection": "Collection", "section": "Section", "model_design": "Design",
    "upload_model_design_photo": "Photo", "approximate_turnover": "Turnover",
    "gross_weight_g": "Weight", "kj_mc": "KJ MC", "discount_mc": "Discount MC",
    "final_mc": "Final MC", "demanded_mc": "Demanded MC", "return_reason": "Reason",
    "remarks": "Remarks", "informed_to_manager": "Manager informed",
    "shop_type": "Shop type", "updated_at": "Updated at",
}
QUERY = """
WITH visits AS (
    SELECT *, btrim("date"::text) AS d FROM gsheet.customer_visit_lost_sales
)
SELECT * FROM visits WHERE
    CASE WHEN d ~ '^[0-9]{1,2}/[0-9]{1,2}/[0-9]{4}$'
        THEN right(d,4)||'-'||lpad(split_part(d,'/',1),2,'0')||'-'||lpad(split_part(d,'/',2),2,'0')
        ELSE left(d,10) END BETWEEN %s AND %s
"""


def numeric(text, key):
    if key == "Turnover":
        text = text.removeprefix("₹").strip()
        if re.fullmatch(r"\d{1,3}(?:,\d{2})*,\d{3}(?:\.\d+)?|\d{1,3}(?:,\d{3})+(?:\.\d+)?", text):
            text = text.replace(",", "")
    elif key.endswith("MC"):
        text = text.removesuffix("%").strip()
    if re.fullmatch(r"\d{1,14}(?:\.\d+)?", text):
        return float(text)
    return None


def normalize(row):
    result = {label: str(row[col]).strip() if row[col] is not None else ""
              for col, label in FIELDS.items()}
    raw = result["Date"]
    visit = datetime.strptime(raw, "%m/%d/%Y") if "/" in raw else datetime.strptime(raw[:10], "%Y-%m-%d")
    result["Date"] = visit.date().isoformat()
    digits = re.sub(r"\D", "", result["Contact"])
    result["Contact"] = "••••••" + digits[-4:] if len(digits) >= 10 else ""
    for key in ("Turnover", "Weight", "KJ MC", "Discount MC", "Final MC", "Demanded MC"):
        result[key + " entry"] = result[key]
        result[key] = numeric(result[key], key)
    final, demand = result["Final MC"], result["Demanded MC"]
    result["MC gap"] = round(final-demand, 4) if None not in (final, demand) else None
    result["Manager informed"] = result["Manager informed"].capitalize()
    return result


def read_visits(start, end):
    prior = start - (end - start) - timedelta(days=1)
    with source_cursor() as cursor:
        cursor.execute(QUERY, (prior.isoformat(), end.isoformat()))
        rows = []
        for row in cursor:
            try:
                rows.append(normalize(row))
            except ValueError:  # Invalid calendar date
                continue
    rows.sort(key=lambda r: (r["Date"], r["Timestamp"], tuple(map(str, r.values()))), reverse=True)
    digest = hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode()).hexdigest()
    return rows, digest
