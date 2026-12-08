import importlib.util
import json
from datetime import datetime, timedelta
from pathlib import Path
from unittest import TestCase
from unittest.mock import MagicMock, patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from flask import Flask
from redis.exceptions import ConnectionError
from sqlalchemy import event, inspect

from app.dashboard.routes import design_variant_supplier_mapping as report
from app.extensions import db
from app.services import design_variant_supplier_cache as cache


class SupplierReportPerformanceTests(TestCase):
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
        self.bypass = patch.object(report, 'cached_mapping_value', side_effect=lambda namespace, params, build, **kwargs: build())
        self.bypass.start()
        self.addCleanup(self.bypass.stop)
        with self.app.test_request_context('/'):
            self.params = report._extract_filter_params()

    def seed(self):
        for party, design, status, days in [('A', '1', 100, 10), ('A', '1', 100, 10),
                ('A', '1', 0, 20), ('A', '2', 90, None), ('A', '3', -10, 100),
                ('B', '1', 100, 30), ('B', '2', None, 40), ('A', None, 100, 50),
                (None, '4', 100, 12)]:
            db.session.add(self.model(party=party, design_uid=design, status=status,
                                      average_delivery_days=days, collection='Heritage', section='Bangles'))
        db.session.commit()

    def test_two_stage_totals_match_original_distinct_counts_and_weighted_average(self):
        self.seed()
        original = report._apply_filters(db.session.query(*report._agg_columns()), self.params).first()
        optimized = report._aggregate_designs(report._apply_filters(db.session.query(self.model), self.params), []).first()
        self.assertEqual(tuple(original)[:4], tuple(optimized)[:4])
        self.assertAlmostEqual(float(original.avg_delivery_days), float(optimized.avg_delivery_days))
        rows, pagination, level = report._fetch_rows(self.params, 2, 1)
        self.assertEqual((pagination.total, level), (3, 'party'))
        self.assertEqual(rows[0]['party'], 'A')
        self.assertEqual((rows[0]['total_designs'], rows[0]['accepted_designs'], rows[0]['pending_designs'], rows[0]['rejected_designs']), (2, 1, 1, 1))
        self.assertEqual(rows[0]['avg_delivery_days'], 22.5)
        unknown, _, _ = report._fetch_rows(self.params, 1, 1)
        self.assertEqual(unknown[0]['party'], 'Unknown')

    def test_percentages_use_unique_designs_and_allow_overlapping_statuses(self):
        self.seed()
        stats = report._calculate_stats(self.params)
        # Removed-only design 3 and null UIDs are excluded from design counts.
        self.assertEqual(stats['total_designs_raw'], 3)
        self.assertEqual((stats['accepted_perc'], stats['pending_perc'], stats['rejected_perc']),
                         (66.7, 33.3, 33.3))
        params = {**self.params, 'party': 'A'}
        stats = report._calculate_stats(params)
        self.assertEqual(stats['total_designs_raw'], 2)
        self.assertEqual((stats['accepted_perc'], stats['pending_perc'], stats['rejected_perc']),
                         (50.0, 50.0, 50.0))
        # Filtering down to the one design with accepted and pending mappings
        # legitimately yields 100% in both statuses.
        self.model.query.filter(self.model.design_uid != '1').delete(synchronize_session=False)
        db.session.commit()
        stats = report._calculate_stats(params)
        self.assertEqual(stats['total_designs_raw'], 1)
        self.assertEqual((stats['accepted_perc'], stats['pending_perc']), (100.0, 100.0))

    def test_empty_filtered_report_preserves_zero_stats(self):
        self.seed()
        params = dict(self.params, party='missing')
        stats = report._compute_stats(params)
        rows, pagination, _ = report._fetch_rows(params, 1, 50)
        self.assertEqual((stats['total_designs'], stats['avg_delivery_days']), ('0', '0.0'))
        self.assertEqual((rows, pagination.total), ([], 0))

    def test_initial_page_never_runs_snapshot_queries(self):
        with self.app.test_request_context('/design-variant-supplier-mapping'), \
             patch.object(report, 'Notification'), patch.object(report, 'render_template', return_value='shell') as render, \
             patch.object(report, '_build_filter_options') as options, \
             patch.object(report, '_compute_stats') as stats, patch.object(report, '_fetch_rows') as rows:
            self.assertEqual(report.design_variant_supplier_mapping(), 'shell')
        for calculation in (options, stats, rows):
            calculation.assert_not_called()
        self.assertEqual(render.call_args.kwargs['rows'], [])

    def test_child_expansion_does_not_recalculate_global_stats(self):
        with self.app.test_request_context('/partial/design-variant-supplier-mapping?parent_level=party&parent_value=A'), \
             patch.object(report, '_fetch_rows', return_value=([], None, 'collection')), \
             patch.object(report, '_compute_stats') as stats, patch.object(report, 'render_template', return_value='children'):
            self.assertEqual(report.get_design_variant_supplier_mapping_partial.__wrapped__(), 'children')
        stats.assert_not_called()

    def test_gallery_first_page_has_no_full_count_or_metadata_grouping(self):
        for number in range(30):
            db.session.add(self.model(design_uid=str(number), design_no=f'D-{number}', party='A'))
        db.session.commit()
        statements = []
        def collect(conn, cursor, statement, params, context, many):
            statements.append(statement)
        event.listen(db.engine, 'before_cursor_execute', collect)
        try:
            with self.app.test_request_context('/?scope_level=party&scope_party=A'), \
                 patch.object(report, 'lookup_design_image_urls', return_value={}):
                response = report.get_design_variant_supplier_mapping_images.__wrapped__()
        finally:
            event.remove(db.engine, 'before_cursor_execute', collect)
        self.assertEqual(len(response.json['designs']), 24)
        self.assertIsNone(response.json['total'])
        self.assertTrue(response.json['has_next'])
        self.assertFalse(any('count(' in sql.lower() for sql in statements))
        self.assertIn('SELECT DISTINCT', statements[0])
        self.assertIn('LIMIT', statements[0])
        self.assertIn(' IN (', statements[1])

    def test_index_migration_can_run_twice(self):
        path = Path(report.__file__).resolve().parents[3] / 'migrations/versions/optimize_design_supplier_report.py'
        spec = importlib.util.spec_from_file_location('dvsm_migration', path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        for index in self.model.__table__.indexes:
            if index.name.startswith('ix_dvsm_'):
                index.drop(db.engine)
        with db.engine.begin() as connection:
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
                migration.upgrade()
            names = {item['name'] for item in inspect(connection).get_indexes(self.model.__tablename__)}
        self.assertTrue({'ix_dvsm_visible_hierarchy', 'ix_dvsm_visible_party_design'} <= names)

    def test_snapshot_version_uses_first_primary_key_row_and_changes_after_refresh(self):
        self.seed()
        statements = []
        def collect(conn, cursor, statement, params, context, many):
            statements.append(statement)
        event.listen(db.engine, 'before_cursor_execute', collect)
        try:
            with self.app.test_request_context('/'):
                first = cache.snapshot_version()
                self.assertEqual(cache.snapshot_version(), first)
            self.assertEqual(len(statements), 1)
            self.assertIn('ORDER BY', statements[0])
            self.assertIn('LIMIT', statements[0])
            self.assertNotIn('max(', statements[0].lower())
        finally:
            event.remove(db.engine, 'before_cursor_execute', collect)
        db.session.query(self.model).delete()
        db.session.add(self.model(design_uid='replacement', updated_at=datetime.utcnow() + timedelta(seconds=1)))
        db.session.commit()
        with self.app.test_request_context('/'):
            self.assertNotEqual(cache.snapshot_version(), first)

    def test_cache_hits_avoid_rebuilding_and_redis_failure_falls_back_once(self):
        self.seed()
        store = {}
        redis = MagicMock()
        redis.get.side_effect = store.get
        class Lease:
            def __init__(self, *args, **kwargs): pass
            def acquire(self): return True
            def publish(self, key, value, ttl): store[key] = value
            def release(self): pass
        build = MagicMock(return_value={'rows': [1, 2]})
        with patch.object(cache, 'client', redis), patch.object(cache, 'ReportCacheLock', Lease):
            with self.app.test_request_context('/'):
                self.assertEqual(cache.cached_mapping_value('test', {}, build), {'rows': [1, 2]})
                self.assertEqual(cache.cached_mapping_value('test', {}, build), {'rows': [1, 2]})
            build.assert_called_once()
            redis.get.reset_mock()
            redis.get.side_effect = ConnectionError('offline')
            with self.app.test_request_context('/'):
                cache.cached_mapping_value('test', {}, build)
                cache.cached_mapping_value('other', {}, build)
            redis.get.assert_called_once()
            self.assertEqual(build.call_count, 3)
