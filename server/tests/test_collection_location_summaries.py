"""Location expansion scope, aggregation, and rendering regression checks."""
import inspect
from datetime import date
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from flask import Flask, render_template, session
from flask_sqlalchemy.query import Query
from sqlalchemy.dialects import postgresql

from app.extensions import db
from app.models import CollectionWiseAverageDeliveryDaysSnapshot as Snapshot
from app.dashboard.routes import collection_wise_average_delivery_days as report


class CollectionLocationSummaryTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__, template_folder=str(
            Path(__file__).resolve().parents[1] / 'app' / 'templates'))
        self.app.config.update(TESTING=True, SECRET_KEY='test-only',
                               SQLALCHEMY_DATABASE_URI='sqlite:///:memory:')
        db.init_app(self.app)
        self.ctx = self.app.test_request_context('/')
        self.ctx.push()
        session.update(user_id='ADMIN', roles=['ADMIN'])
        Snapshot.__table__.create(db.engine)
        db.session.add_all([
            Snapshot(id=1, collection='Collection', master_collection='Master A',
                     location='Branch A', delivery_days=10, section='Ring'),
            Snapshot(id=2, collection='Collection', master_collection='Master A',
                     location='Branch A', delivery_days=20, section='Ring'),
            Snapshot(id=3, collection='Collection', master_collection='Master A',
                     location='Branch B', delivery_days=30, section='Chain'),
            Snapshot(id=4, collection='Collection', master_collection='Master B',
                     location='Branch A', delivery_days=90),
            Snapshot(id=5, collection='Collection', master_collection=None,
                     location=None, delivery_days=40),
        ])
        db.session.commit()

    def tearDown(self):
        db.session.remove()
        db.engine.dispose()
        self.ctx.pop()

    def expansion_query(self, collection='Collection', master='Master A'):
        captured = []

        def paginate(query, **kwargs):
            captured.append(query)
            return SimpleNamespace(items=[], pages=1, total=0)

        with self.app.test_request_context('/', query_string={
                'group_key': json.dumps({'collection': collection, 'master_collection': master})}):
            session.update(user_id='ADMIN', roles=['ADMIN'])
            with patch.object(Query, 'paginate', autospec=True, side_effect=paginate):
                inspect.unwrap(report.get_collection_wise_average_delivery_days_collection_rows)()
        return captured[0]

    def test_location_totals_reconcile_and_keep_master_collection_scope(self):
        query = self.expansion_query()
        _, metrics = report.build_collection_summary_query({})
        # SQLite can verify counts and targets; production duration/percentile SQL
        # uses PostgreSQL date arithmetic and is checked separately below.
        rows = query.with_entities(Snapshot.location, metrics['barcode_count'],
                                   metrics['avg_delivery_days'], metrics['section_count']).all()
        self.assertEqual([tuple(row) for row in rows],
                         [('Branch A', 2, 15.0, 1), ('Branch B', 1, 30.0, 1)])
        parent, _ = report.build_collection_summary_query({})
        count, target = parent.filter(Snapshot.collection == 'Collection',
                                      Snapshot.master_collection == 'Master A').with_entities(
                                          metrics['barcode_count'], metrics['avg_delivery_days']).one()
        self.assertEqual(sum(row[1] for row in rows), count)
        self.assertEqual(sum(row[1] * row[2] for row in rows) / count, target)

    def test_null_master_and_location_are_preserved(self):
        query = self.expansion_query(master=None)
        _, metrics = report.build_collection_summary_query({})
        self.assertEqual([tuple(row) for row in query.with_entities(
            Snapshot.location, metrics['barcode_count']).all()], [(None, 1)])

    def test_barcode_weight_totals_follow_group_and_location_filters(self):
        from decimal import Decimal
        for record_id, weight in [(1, '10.125'), (2, None), (3, '20.250'), (4, '100')]:
            db.session.get(Snapshot, record_id).weight = Decimal(weight) if weight else None
        db.session.commit()
        query, metrics = report.build_collection_summary_query({})
        total = query.filter(Snapshot.master_collection == 'Master A').with_entities(
            metrics['total_weight']).scalar()
        self.assertEqual(total, Decimal('30.375'))
        query, metrics = report.build_collection_summary_query({'location': 'Branch A'})
        self.assertEqual(query.filter(Snapshot.master_collection == 'Master A').with_entities(
            metrics['total_weight']).scalar(), Decimal('10.125'))
        query, metrics = report.build_collection_summary_query({}, by_location=True)
        self.assertEqual(query.filter(Snapshot.location.is_(None)).with_entities(
            metrics['total_weight']).scalar(), 0)

    def test_filters_and_owner_visibility_apply_before_aggregation(self):
        session.update(user_id='UNMAPPED', roles=['READER'])
        query, metrics = report.build_collection_summary_query({'location': 'Branch A'}, by_location=True)
        self.assertEqual(query.with_entities(metrics['barcode_count']).all(), [])
        session.update(user_id='ADMIN', roles=['ADMIN'])
        query, metrics = report.build_collection_summary_query({'location': 'Branch B'}, by_location=True)
        self.assertEqual(query.with_entities(metrics['barcode_count']).scalar(), 1)

    def test_postgres_query_reuses_summary_formulas_and_groups_by_location(self):
        query = self.expansion_query()
        sql = str(query.statement.compile(dialect=postgresql.dialect(),
                                          compile_kwargs={'literal_binds': True}))
        self.assertIn('percentile_cont(0.5)', sql)
        self.assertIn(f'{Snapshot.__tablename__}.in_transit_days', sql)
        grouping = sql.split('GROUP BY ')[1].split('ORDER BY ')[0]
        for column in ['collection', 'master_collection', 'location']:
            self.assertIn(f'{Snapshot.__tablename__}.{column}', grouping)

    def test_invalid_group_is_rejected(self):
        for key in [None, {}, {'collection': 'Collection'},
                    {'collection': [], 'master_collection': 'Master A'}]:
            with self.subTest(key=key), self.app.test_request_context(
                    '/', query_string={'group_key': json.dumps(key)}):
                _, status = inspect.unwrap(
                    report.get_collection_wise_average_delivery_days_collection_rows)()
                self.assertEqual(status, 400)

    def test_render_has_same_nine_columns_and_no_barcode_timeline(self):
        _, metrics = report.build_collection_summary_query({})
        row = {key: None for key in metrics}
        row.update(collection='Collection', master_collection='Master A', location='Branch A',
                   barcode_count=3, total_weight=1234.567, section_count=2, type_count=1, sla_delayed_count=0,
                   received_inshop_count=0, awaiting_inshop_count=3)
        html = render_template('partials/_view_collection_wise_average_delivery_days_rows.html',
                               rows=[SimpleNamespace(**row)], page=1, per_page=25,
                               total_pages=1, total_records=1)
        self.assertEqual(html.count('<td '), 10)
        self.assertIn('data-location-toggle', html)
        self.assertIn('data-location-barcode-content', html)
        for text in ['Branch A', '3 barcodes · 1,234.567 g · Master A', '3 awaiting', '1 locations', '—']:
            self.assertIn(text, html)
        self.assertNotIn('data-detail=', html)
        self.assertNotIn('role="button"', html)
        row.update(avg_party_to_shop_days=18.5, avg_tat_days=15.0,
                   avg_sla_variance=2.0, compliance_pct=75.0)
        html = render_template('partials/_view_collection_wise_average_delivery_days_rows.html',
                               rows=[SimpleNamespace(**row)], page=1, per_page=25,
                               total_pages=1, total_records=1)
        for text in ['18.5d', '15.0d', '+2.0d', '75.0%', 'bg-amber-500']:
            self.assertIn(text, html)

    def barcode_response(self, *, master='Master A', location='Branch A', roles=None, **filters):
        params = {'group_key': json.dumps({'collection': 'Collection',
                  'master_collection': master, 'location': location}), **filters}
        with self.app.test_request_context('/', query_string=params):
            session.update(user_id='ADMIN' if roles is None else 'UNMAPPED',
                           roles=['ADMIN'] if roles is None else roles)
            return inspect.unwrap(report.get_collection_location_barcode_rows)()

    def test_barcode_expansion_scope_counts_and_pagination(self):
        for record in Snapshot.query.all():
            record.barcode_no = f'BARCODE-{record.id}'
            record.ordered_date = date(2026, 1, record.id)
        db.session.commit()
        html = self.barcode_response()
        self.assertIn('BARCODE-1', html)
        self.assertIn('BARCODE-2', html)
        for barcode in ['BARCODE-3', 'BARCODE-4', 'BARCODE-5']:
            self.assertNotIn(barcode, html)
        self.assertIn('of 2 barcodes', html)
        self.assertLess(html.index('BARCODE-2'), html.index('BARCODE-1'))
        html = self.barcode_response(barcode_per_page=1)
        self.assertIn('BARCODE-2', html)
        self.assertNotIn('BARCODE-1', html)
        self.assertIn('Page 1 of 2', html)
        html = self.barcode_response(barcode_per_page=1, barcode_page=2)
        self.assertIn('BARCODE-1', html)
        self.assertNotIn('BARCODE-2', html)
        self.assertIn('Page 2 of 2', html)
        # Stable descending id ordering when dates tie.
        Snapshot.query.update({'ordered_date': date(2026, 1, 1)})
        db.session.commit()
        html = self.barcode_response()
        self.assertLess(html.index('BARCODE-2'), html.index('BARCODE-1'))

    def test_barcode_expansion_keeps_filters_and_owner_visibility(self):
        for html in [self.barcode_response(roles=['READER']),
                     self.barcode_response(location='Branch A', section='Chain'),
                     self.barcode_response(location='Branch A', search='does-not-exist')]:
            self.assertIn('No matching barcode records', html)

    def test_barcode_null_location_and_master_are_exact(self):
        db.session.get(Snapshot, 5).barcode_no = 'NULL-LOCATION-BARCODE'
        db.session.commit()
        html = self.barcode_response(master=None, location=None)
        self.assertIn('NULL-LOCATION-BARCODE', html)
        self.assertIn('of 1 barcodes', html)
        self.assertNotIn('NULL-LOCATION-BARCODE', self.barcode_response())

    def test_barcode_invalid_group_is_rejected(self):
        for key in [None, {}, {'collection': 'Collection', 'master_collection': 'Master A'},
                    {'collection': 'Collection', 'master_collection': 'Master A', 'location': []}]:
            with self.subTest(key=key), self.app.test_request_context(
                    '/', query_string={'group_key': json.dumps(key)}):
                _, status = inspect.unwrap(report.get_collection_location_barcode_rows)()
                self.assertEqual(status, 400)

    def test_barcode_render_has_nine_columns_targets_and_timeline(self):
        record = db.session.get(Snapshot, 3)
        record.barcode_no = 'DETAIL-BARCODE'
        record.ordered_date = date(2026, 1, 1)
        record.morr_received_date = date(2026, 2, 5)
        record.muziris_inshop_received_date = date(2026, 2, 10)
        record.in_transit_days = 3
        db.session.commit()
        html = self.barcode_response(location='Branch B')
        self.assertEqual(html.count('<td '), 9)
        for text in ['DETAIL-BARCODE', 'data-detail=', 'delivery-report-row',
                     '40d', '35d', '5d', 'Target 36d', 'Target 30d',
                     'Target 3d', '+2d', 'Delayed', '10-Feb-2026']:
            self.assertIn(text, html)
        self.assertIn('data-location-barcode-page', html)
        self.assertNotIn('data-collection-detail-page', html)

    def test_barcode_query_failure_returns_retryable_error(self):
        with patch.object(report, 'build_snapshot_query', side_effect=RuntimeError('test error')), \
             patch.object(report.logger, 'exception'):
            html, status = self.barcode_response()
        self.assertEqual(status, 500)
        self.assertIn('Unable to load barcode records.', html)


if __name__ == '__main__':
    unittest.main()
