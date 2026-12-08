from unittest import TestCase
from unittest.mock import patch

from flask import Flask
from sqlalchemy import event

from app.dashboard.routes import design_variant_supplier_mapping as report
from app.extensions import db


class SupplierReportSortingTests(TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(SQLALCHEMY_DATABASE_URI='sqlite://', SQLALCHEMY_TRACK_MODIFICATIONS=False)
        db.init_app(self.app)
        self.ctx = self.app.app_context()
        self.ctx.push()
        self.addCleanup(self.ctx.pop)
        self.addCleanup(db.session.remove)
        self.model = report.DesignVariantSupplierMappingSnapshot
        self.model.__table__.create(db.engine)
        self.cache_patch = patch.object(report, 'cached_mapping_value', side_effect=lambda name, key, build, **kwargs: build())
        self.cached = self.cache_patch.start()
        self.addCleanup(self.cache_patch.stop)
        with self.app.test_request_context('/'):
            self.params = report._extract_filter_params()
        for party, statuses, days in [('A', [100, 0, 90], 10), ('B', [100, 100], 20), ('C', [0, 0, 0, 90], 5)]:
            for index, status in enumerate(statuses):
                self.add(party, str(index), status, days)
        self.add('A', '0', 100, 10)  # Duplicate mapping must not inflate design sort keys.
        db.session.commit()

    def add(self, party, design, status, days, collection='Main', section='Section'):
        db.session.add(self.model(party=party, design_uid=party + design, status=status,
                                  average_delivery_days=days, collection=collection, section=section,
                                  make='Silver' if party == 'C' else 'Gold'))

    def fetch(self, key='hierarchy', direction='asc', page=1, per_page=50, **kwargs):
        return report._fetch_rows(self.params, page, per_page, sort_by=key, sort_dir=direction, **kwargs)

    def test_name_sort_both_directions(self):
        for direction, expected in [('asc', ['A', 'B', 'C']), ('desc', ['C', 'B', 'A'])]:
            rows, _, _ = self.fetch(direction=direction)
            self.assertEqual([row['party'] for row in rows], expected)

    def test_each_metric_sorts_numerically_and_stabilizes_ties(self):
        for key, expected in [
            ('total_designs', ['C', 'A', 'B']), ('accepted_designs', ['B', 'A', 'C']),
            ('pending_designs', ['C', 'A', 'B']), ('rejected_designs', ['A', 'C', 'B']),
            ('avg_delivery_days', ['B', 'A', 'C']), ('accepted_pct', ['B', 'A', 'C']),
        ]:
            rows, _, _ = self.fetch(key, 'desc')
            self.assertEqual([row['party'] for row in rows], expected, key)
        rows, _, _ = self.fetch('total_designs', 'asc')
        self.assertEqual([row['party'] for row in rows], ['B', 'A', 'C'])

    def test_metric_sort_precedes_pagination_over_full_result(self):
        rows, first, _ = self.fetch('total_designs', 'desc', per_page=2)
        self.assertEqual([row['party'] for row in rows], ['C', 'A'])
        self.assertEqual(first.total, 3)
        self.assertTrue(first.has_next)
        rows, second, _ = self.fetch('total_designs', 'desc', page=2, per_page=2)
        self.assertEqual([row['party'] for row in rows], ['B'])
        self.assertEqual(second.total, 3)
        self.assertTrue(second.has_prev)
        self.assertFalse(second.has_next)
        rows, beyond, _ = self.fetch('total_designs', 'desc', page=5, per_page=2)
        self.assertEqual((rows, beyond.total), ([], 3))

    def test_percentage_handles_zero_designs_and_numeric_ties(self):
        db.session.add(self.model(party='Z', design_uid=None, status=100))
        db.session.commit()
        rows, _, _ = self.fetch('accepted_pct', 'asc')
        self.assertEqual([row['party'] for row in rows], ['C', 'Z', 'A', 'B'])

    def test_sort_still_applies_current_filters(self):
        self.params['make'] = 'Gold'
        rows, pagination, _ = self.fetch('total_designs', 'desc')
        self.assertEqual([row['party'] for row in rows], ['A', 'B'])
        self.assertEqual(pagination.total, 2)

    def test_children_use_same_metric_and_name_directions(self):
        self.add('A', 'extra', 100, 1, collection='Extra')
        db.session.commit()
        rows, _, level = self.fetch('total_designs', 'desc', parent_level='party', parent_value='A')
        self.assertEqual(level, 'collection')
        self.assertEqual([row['collection'] for row in rows], ['Main', 'Extra'])
        self.assertTrue(all(row['party'] == 'A' for row in rows))
        rows, _, _ = self.fetch(direction='desc', parent_level='party', parent_value='A')
        self.assertEqual([row['collection'] for row in rows], ['Main', 'Extra'])

    def test_unknown_sort_arguments_use_safe_defaults(self):
        rows, _, _ = self.fetch('total_designs; DROP TABLE x', 'invalid')
        self.assertEqual([row['party'] for row in rows], ['A', 'B', 'C'])
        self.assertEqual(self.cached.call_args.args[1][-2:], ['hierarchy', 'asc'])

    def test_sort_column_and_direction_have_distinct_cache_keys(self):
        self.fetch('accepted_designs', 'desc')
        first = self.cached.call_args.args[1]
        self.fetch('accepted_designs', 'asc')
        second = self.cached.call_args.args[1]
        self.fetch('accepted_pct', 'desc')
        third = self.cached.call_args.args[1]
        self.assertNotEqual(first, second)
        self.assertNotEqual(first, third)

    def test_metric_paging_does_not_repeat_aggregate_for_count(self):
        statements = []
        def collect(conn, cursor, statement, params, context, many):
            statements.append(statement)
        event.listen(db.engine, 'before_cursor_execute', collect)
        try:
            self.fetch('total_designs', 'desc', per_page=1)
        finally:
            event.remove(db.engine, 'before_cursor_execute', collect)
        self.assertEqual(len(statements), 1)
        self.assertIn('OVER ()', statements[0])

    def test_ajax_endpoint_passes_validated_sort_to_query_and_template(self):
        with self.app.test_request_context('/?sort_by=pending_designs&sort_dir=desc'), \
             patch.object(report, '_fetch_rows', return_value=([], None, 'party')) as rows, \
             patch.object(report, '_compute_stats', return_value={}), \
             patch.object(report, 'render_template', return_value='sorted') as render:
            self.assertEqual(report.get_design_variant_supplier_mapping_partial.__wrapped__(), 'sorted')
        self.assertEqual(rows.call_args.kwargs['sort_by'], 'pending_designs')
        self.assertEqual(rows.call_args.kwargs['sort_dir'], 'desc')
        self.assertEqual(render.call_args.kwargs['sort_by'], 'pending_designs')
