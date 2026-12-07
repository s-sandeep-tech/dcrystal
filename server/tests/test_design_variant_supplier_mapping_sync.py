import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.utils import sync_tasks as sync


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

    def run_sync(self, attempts, fail_insert=False):
        connections = []
        buffers = []
        real_tempfile = tempfile.TemporaryFile
        real_insert = self.session.bulk_insert_mappings
        insert_calls = []

        def connect():
            connection = MagicMock()
            connection.cursor.return_value.__enter__.return_value.fetchmany.side_effect = attempts[len(connections)]
            connections.append(connection)
            return connection

        def buffer(*args, **kwargs):
            result = real_tempfile(*args, **kwargs)
            buffers.append(result)
            return result

        def insert(*args, **kwargs):
            # The source is fully consumed and closed before any local insert.
            connections[-1].close.assert_called_once()
            insert_calls.append((args, kwargs))
            if fail_insert:
                raise RuntimeError('local write failed')
            return real_insert(*args, **kwargs)

        with patch.object(sync, 'db', SimpleNamespace(engine=self.engine, session=self.session)), \
             patch.object(sync, 'get_external_db_connection', side_effect=connect), \
             patch.object(sync, 'emit_combined_sync_update'), \
             patch.object(sync, 'clear_report_cache') as clear_cache, \
             patch.object(sync.time, 'sleep') as sleep, \
             patch.object(sync.logger, 'exception'), \
             patch.object(sync.tempfile, 'TemporaryFile', side_effect=buffer), \
             patch.object(self.session, 'bulk_insert_mappings', side_effect=insert):
            result = sync.sync_design_variant_supplier_mapping_data_task()
        self.assertEqual(len(connections), len(attempts))
        self.assertEqual(sleep.call_count, len(attempts) - 1)
        for call in sleep.call_args_list:
            self.assertEqual(call.args, (5,))
        for connection in connections:
            connection.close.assert_called_once()
            connection.set_session.assert_called_once_with(readonly=True, autocommit=False)
            cursor = connection.cursor.return_value.__enter__.return_value
            cursor.fetchall.assert_not_called()
            self.assertTrue(all(call.args == (10000,) for call in cursor.fetchmany.call_args_list))
        self.assertTrue(all(item.closed for item in buffers))
        self.assertEqual(clear_cache.call_count, int(result['status'] == 'success'))
        return result, insert_calls

    def test_multiple_batches_normalize_values_and_replace_snapshot(self):
        row = {'make': ' Gold ', 'group': ' Rings ', 'party': '  ',
               'status': '1', 'average_delivery_days': 'invalid', 'purity': 916,
               'design_uid': 123, 'design_no': ' D1 ', 'design_name': ' Ring '}
        result, calls = self.run_sync([[[row], [{'design_uid': 'second', 'average_delivery_days': '12'}], []]])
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
        result, calls = self.run_sync([failure] * 10)
        self.assertEqual(result['status'], 'error')
        self.assertIn('after 10 attempts', result['message'])
        self.assertEqual(calls, [])
        self.assertEqual(self.session.query(self.model).one().design_uid, 'previous')

    def test_retry_discards_partial_source_and_reconnects(self):
        failures = [[[{'design_uid': 'partial'}], RuntimeError('SSL connection closed')]] * 9
        result, _ = self.run_sync(failures + [[[{'design_uid': 'complete'}], []]])
        self.assertEqual(result, {'status': 'success', 'count': 1})
        self.assertEqual(self.session.query(self.model).one().design_uid, 'complete')

    def test_local_insert_failure_rolls_back_snapshot_replacement(self):
        result, _ = self.run_sync([[[{'design_uid': 'new'}], []]] * 10, fail_insert=True)
        self.assertEqual(result['status'], 'error')
        self.assertEqual(self.session.query(self.model).one().design_uid, 'previous')

    def test_empty_source_replaces_snapshot_with_empty_snapshot(self):
        result, calls = self.run_sync([[[]]])
        self.assertEqual(result, {'status': 'success', 'count': 0})
        self.assertEqual(calls, [])
        self.assertEqual(self.session.query(self.model).count(), 0)
