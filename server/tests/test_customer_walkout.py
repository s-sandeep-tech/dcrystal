from datetime import date
from inspect import unwrap
from io import BytesIO
import unittest
from unittest.mock import patch

from flask import Flask
from openpyxl import load_workbook

from app.dashboard.routes.customer_walkout import export_walkouts
from app.services.customer_walkout import FIELDS, normalize, read_visits


def example():
    return dict(
        dict.fromkeys(FIELDS),
        date="12/30/2026",
        approximate_turnover="UP TO ONE LACKS",
        gross_weight_g="6-7",
        discount_mc="25%",
        final_mc="18.6",
        demanded_mc="No issue",
        contact_number="0000000123",
        remarks="=1+1",
    )


class WalkoutTests(unittest.TestCase):
    def test_ranges(self):
        visit = normalize(example())
        self.assertEqual(visit["Date"], "2026-12-30")
        self.assertEqual(visit["Weight entry"], "6-7")
        self.assertEqual(visit["Discount MC"], 25)
        self.assertEqual(visit["Contact"], "••••••0123")
        for key in ("MC gap", "Weight", "Turnover", "Demanded MC"):
            self.assertIsNone(visit[key])

    @patch("app.services.customer_walkout.source_cursor")
    def test_query(self, source):
        cursor = source.return_value.__enter__.return_value
        cursor.__iter__.return_value = [
            dict(example(), demanded_mc="15%", approximate_turnover="₹1,20,000")
        ]
        visits, _ = read_visits(date(2026, 12, 30), date(2026, 12, 30))
        sql, params = cursor.execute.call_args.args
        self.assertIn("gsheet.customer_visit_lost_sales", sql)
        self.assertEqual(params, ("2026-12-29", "2026-12-30"))
        self.assertEqual(visits[0]["MC gap"], 3.6)
        self.assertEqual(visits[0]["Turnover"], 120000)

    @patch("app.dashboard.routes.customer_walkout.read_visits")
    def test_filtered_export(self, source):
        source.return_value = ([normalize(example())], "current")
        app = Flask(__name__)
        app.add_url_rule("/", view_func=unwrap(export_walkouts), methods=["POST"])
        client = app.test_client()
        payload = {"end": "2026-12-31", "ids": [0], "snapshot": "current"}
        result = client.post("/", json=payload)
        self.assertEqual(result.status_code, 200)
        workbook = load_workbook(BytesIO(result.data))
        sheet = workbook.active
        self.assertEqual(sheet.max_row, 2)
        self.assertEqual(next(c for c in sheet[2] if c.value == "=1+1").data_type, "s")
        self.assertEqual(client.post("/", json=dict(payload, ids=[-1])).status_code, 400)
        self.assertEqual(client.post("/", json=dict(payload, snapshot="old")).status_code, 409)

    @patch("app.utils.sync_tasks.psycopg2.connect")
    def test_walkouts_use_external_kjch_database(self, connect):
        from app.utils.sync_tasks import get_kjch_db_connection

        get_kjch_db_connection()
        original = connect.call_args.kwargs.copy()
        self.assertEqual(original.pop("database"), "KJCHPilotDB")
        connect.reset_mock()
        read_visits(date(2026, 12, 30), date(2026, 12, 30))
        connect.assert_called_once()
        actual = connect.call_args.kwargs.copy()
        self.assertEqual(actual.pop("database"), "extenaldatadb")
        self.assertTrue(actual == original, "Only the database name should change")
        connect.return_value.set_session.assert_called_once_with(readonly=True, autocommit=False)
        connect.return_value.close.assert_called_once()

    def test_database_diagnostic(self):
        from psycopg2 import OperationalError
        from app.dashboard.routes.customer_walkout import database_diagnostic

        msg = 'could not translate host name "example.invalid" to address'
        self.assertEqual(database_diagnostic(OperationalError(msg)), "OperationalError: " + msg)
        for text in ("password='private value'", "postgresql://user:private@example.invalid/db"):
            self.assertNotIn("private", database_diagnostic(OperationalError(text)))


class WalkoutViewTests(unittest.TestCase):
    def setUp(self):
        from pathlib import Path
        from app.dashboard.routes.customer_walkout import walkout_view

        app = Flask(
            __name__, template_folder=str(Path(__file__).resolve().parents[1] / "app/templates")
        )
        app.testing = True
        app.add_url_rule("/view", view_func=unwrap(walkout_view), methods=["POST"])
        app.add_url_rule("/export", view_func=unwrap(export_walkouts), methods=["POST"])
        self.client = app.test_client()
        self.period = {"start": "2026-12-30", "end": "2026-12-30"}
        self.rows = [
            normalize(
                dict(
                    example(),
                    customer_name=f"Customer {i:02}",
                    state="Kerala" if i < 22 else "Karnataka",
                    final_mc="0",
                    demanded_mc="0",
                    shop_name="A&B",
                    remarks="<script>unsafe()</script>",
                )
            )
            for i in range(25)
        ]
        source = patch(
            "app.dashboard.routes.customer_walkout.read_visits", return_value=(self.rows, "v1")
        )
        self.source = source.start()
        self.addCleanup(source.stop)

    def view(self, **params):
        response = self.client.post("/view", data={**self.period, **params})
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])
        return response.get_data(as_text=True)

    def test_partial_only_contains_current_page(self):
        html = self.view()
        self.assertNotIn("<html", html)
        self.assertNotIn('id="visits"', html)
        self.assertIn("Customer 19", html)
        self.assertNotIn("Customer 20", html)
        self.assertIn("0.00 pp", html)
        self.assertIn("6-7", html)
        self.assertNotIn("<script>unsafe()", html)
        self.assertIn("&lt;script&gt;unsafe()", html)
        self.assertIn("Customer 20", self.view(page=2))

    def test_filters_match_all_exported_pages(self):
        html = self.view(**{"wo-field-0": "Kerala", "page": 2, "gallery": 1})
        self.assertIn('data-count="22"', html)
        self.assertIn('class="gallery"', html)
        self.assertIn("Customer 21", html)
        self.assertNotIn("Customer 22", html)
        response = self.client.post(
            "/export", json={**self.period, "snapshot": "v1", "filters": "wo-field-0=Kerala&page=2"}
        )
        self.assertEqual(load_workbook(BytesIO(response.data)).active.max_row, 23)

    def test_empty_search_and_drilldown(self):
        self.assertIn("No matching visits", self.view(search="unknown"))
        html = self.view(group1="State", group2="Shop", expanded='{"State":"Kerala"}')
        self.assertIn('aria-expanded="true"', html)
        self.assertIn("A&amp;B", html)
        self.assertIn('data-count="1"', self.view(search="customer 23"))
