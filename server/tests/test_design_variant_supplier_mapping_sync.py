import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.utils import sync_tasks as sync
from app.utils.cache_utils import clear_report_cache as actual_clear_report_cache


class DesignVariantSupplierMappingSyncTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://')
        self.model = sync.DesignVariantSupplierMappingSnapshot
        self.model.__table__.create(self.engine)
        self.session = Session(self.engine)
        self.session.add(self.model(design_uid='previous'))
        self.session.commit()
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.session.close)

    def run_sync(self, pages, fail_insert=False, fail_cache=False):
        buffers = []
        real_tempfile = tempfile.TemporaryFile
        real_insert = self.session.bulk_insert_mappings
        insert_calls = []
        source_closed = False

        def fetch(connect, source_buffer, emit):
            nonlocal source_closed
            count = 0
            for page in pages:
                if isinstance(page, Exception):
                    raise page
                sync.pickle.dump(page, source_buffer)
                count += len(page)
            source_closed = True
            return count

        def buffer(*args, **kwargs):
            result = real_tempfile(*args, **kwargs)
            buffers.append(result)
            return result

        def insert(*args, **kwargs):
            self.assertTrue(source_closed)
            insert_calls.append((args, kwargs))
            if fail_insert:
                raise RuntimeError('local write failed')
            return real_insert(*args, **kwargs)

        cache_client = MagicMock()
        cache_client.scan_iter.return_value = []

        def clear_cache(client):
            # Verify the real helper signature and that commit precedes Redis.
            self.assertIs(client, cache_client)
            self.assertFalse(self.session.in_transaction())
            if fail_cache:
                raise RuntimeError('Redis unavailable')
            return actual_clear_report_cache(client)

        with patch.object(sync, 'db', SimpleNamespace(engine=self.engine, session=self.session)), \
             patch.object(sync, 'fetch_mapping_batches', side_effect=fetch), \
             patch.object(sync, 'emit_combined_sync_update') as emit, \
             patch.object(sync, 'redis_client', cache_client), \
             patch.object(sync, 'clear_report_cache', autospec=True, side_effect=clear_cache) as cache_call, \
             patch.object(self.session, 'rollback', wraps=self.session.rollback) as rollback, \
             patch.object(sync.logger, 'warning') as warning, \
             patch.object(sync.logger, 'exception'), \
             patch.object(sync.tempfile, 'TemporaryFile', side_effect=buffer), \
             patch.object(self.session, 'bulk_insert_mappings', side_effect=insert):
            result = sync.sync_design_variant_supplier_mapping_data_task()
        self.assertTrue(all(item.closed for item in buffers))
        if result['status'] == 'success':
            cache_call.assert_called_once_with(cache_client)
            rollback.assert_not_called()
            self.assertEqual(emit.call_args.args[0], 'success')
            if fail_cache:
                warning.assert_called_once()
                self.assertIn('snapshot is saved', emit.call_args.args[1])
        else:
            cache_call.assert_not_called()
        return result, insert_calls

    def test_multiple_batches_normalize_values_and_replace_snapshot(self):
        row = {'make': ' Gold ', 'group': ' Rings ', 'party': '  ',
               'status': '1', 'average_delivery_days': 'invalid', 'purity': 916,
               'design_uid': 123, 'design_no': ' D1 ', 'design_name': ' Ring '}
        result, calls = self.run_sync([[row], [{'design_uid': 'second', 'average_delivery_days': '12'}]])
        self.assertEqual(result, {'status': 'success', 'count': 2})
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(kwargs == {'render_nulls': True} for _, kwargs in calls))
        first, second = self.session.query(self.model).order_by(self.model.id).all()
        self.assertEqual((first.make, first.group_name, first.purity, first.design_uid),
                         ('Gold', 'Rings', '916', '123'))
        self.assertEqual((first.party, first.status, first.average_delivery_days), (None, 1, None))
        self.assertEqual(second.average_delivery_days, 12)
        self.assertEqual(first.updated_at, second.updated_at)
        self.assertEqual(first.snapshot_date, second.snapshot_date)

    def test_mid_fetch_disconnect_never_deletes_previous_snapshot(self):
        failure = [[{'design_uid': 'partial'}], RuntimeError('SSL connection closed')]
        result, calls = self.run_sync(failure)
        self.assertEqual(result['status'], 'error')
        self.assertEqual(calls, [])
        self.assertEqual(self.session.query(self.model).one().design_uid, 'previous')

    def test_local_insert_failure_rolls_back_snapshot_replacement(self):
        result, _ = self.run_sync([[{'design_uid': 'new'}]], fail_insert=True)
        self.assertEqual(result['status'], 'error')
        self.assertEqual(self.session.query(self.model).one().design_uid, 'previous')

    def test_empty_source_replaces_snapshot_with_empty_snapshot(self):
        result, calls = self.run_sync([])
        self.assertEqual(result, {'status': 'success', 'count': 0})
        self.assertEqual(calls, [])
        self.assertEqual(self.session.query(self.model).count(), 0)

    def test_cache_failure_reports_success_and_keeps_committed_snapshot(self):
        result, _ = self.run_sync([[{'design_uid': 'saved'}]], fail_cache=True)
        self.assertEqual(result['status'], 'success')
        self.assertEqual(result['count'], 1)
        self.assertIn('cache could not be cleared', result['warning'])
        self.assertEqual(self.session.query(self.model).one().design_uid, 'saved')
