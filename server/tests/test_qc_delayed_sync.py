import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

from app.utils import sync_tasks as sync


class QCDelayedSyncTests(unittest.TestCase):
    def source_attempt(self, pages):
        connection = MagicMock()
        settings_context = MagicMock()
        query_context = MagicMock()
        connection.cursor.side_effect = [settings_context, query_context]
        settings_cursor = settings_context.__enter__.return_value
        cursor = query_context.__enter__.return_value
        order = MagicMock()
        order.attach_mock(settings_cursor.execute, 'configure')
        order.attach_mock(cursor.execute, 'query')
        cursor.fetchmany.side_effect = pages
        return connection, cursor, order

    def run_sync(self, pages, *retry_pages):
        attempts = [self.source_attempt(batch_pages) for batch_pages in (pages, *retry_pages)]
        session = MagicMock()
        session.execute.return_value.scalar_one.return_value = date(2026, 11, 19)
        with patch.object(sync, 'get_external_db_connection', side_effect=[a[0] for a in attempts]) as connect, \
             patch.object(sync, 'db', SimpleNamespace(session=session)), \
             patch.object(sync, 'emit_sync_update'), patch.object(sync.time, 'sleep') as sleep:
            result = sync.sync_qc_delayed_data_task()
        self.assertEqual(connect.call_count, len(attempts))
        self.assertEqual(sleep.call_args_list, [call(5)] * len(retry_pages))
        for connection, cursor, order in attempts:
            connection.set_session.assert_called_once_with(readonly=True, autocommit=False)
            self.assertEqual(connection.cursor.call_args.kwargs['name'], 'qc_delayed_sync')
            query = cursor.execute.call_args.args[0]
            self.assertEqual(order.mock_calls, [
                call.configure('SET LOCAL statement_timeout = 0'),
                call.configure("SELECT ext_view_v2.set_view_mode('Pending')"),
                call.query(query),
            ])
            self.assertTrue(query.lstrip().startswith('WITH qc_base AS MATERIALIZED'))
            self.assertNotIn('set_view_mode', query)
            connection.close.assert_called_once()
            cursor.fetchall.assert_not_called()
            for fetch in cursor.fetchmany.call_args_list:
                self.assertEqual(fetch.args, (30_000,))
        return result, session

    def test_full_and_partial_batches_preserve_source_values(self):
        row = {'order_id': 42, 'office': 'RO1', 'make_owner': None,
               'collection_owner': 'Owner', 'collection': 'Collection', 'supplier': 'Supplier',
               'pieces': 1, 'weight': None, 'qc_completion_status': 'Pending', 'qc_request_no': 'QC1',
               'qc_date': date(2026, 11, 1), 'qc_received_delivery_challan': 'DC1',
               'receipt_no': 'Receipt1', 'qc_received_on': date(2026, 11, 2), 'cancelled_on': None}
        result, session = self.run_sync([[row] * 30_000, [row], []])
        self.assertEqual(result, {'status': 'success', 'count': 30_001})
        batches = session.bulk_insert_mappings.call_args_list
        self.assertEqual([len(batch.args[1]) for batch in batches], [30_000, 1])
        expected = dict(row, snapshot_date=date.today())
        expected.pop('cancelled_on')
        self.assertEqual(batches[1].args, (sync.QCDelayedSnapshot, [expected]))
        session.commit.assert_called_once()
        session.rollback.assert_not_called()
        session.add_all.assert_not_called()

    def test_fetch_failure_rolls_back_loaded_batches(self):
        result, session = self.run_sync([[{'order_id': 42}], RuntimeError('source disconnected')])
        self.assertEqual(result['status'], 'error')
        session.bulk_insert_mappings.assert_called_once()
        session.commit.assert_not_called()
        session.rollback.assert_called_once()

    def test_first_fetch_failure_preserves_snapshot(self):
        result, session = self.run_sync([RuntimeError('first fetch failed')])
        self.assertEqual(result['status'], 'error')
        session.query.assert_not_called()
        session.rollback.assert_called_once()

    def test_recovery_conflict_rolls_back_partial_load_and_restarts(self):
        conflict = sync.psycopg2.errors.SerializationFailure('canceling statement due to conflict with recovery')
        result, session = self.run_sync([[{'order_id': 42}], conflict], [[{'order_id': 43}], []])
        self.assertEqual(result, {'status': 'success', 'count': 1})
        first, second = session.bulk_insert_mappings.call_args_list
        self.assertEqual(first.args[1][0]['order_id'], 42)
        self.assertEqual(second.args[1][0]['order_id'], 43)
        session.rollback.assert_called_once()
        session.commit.assert_called_once()
        transaction_calls = [name for name, _, _ in session.mock_calls
                             if name in {'bulk_insert_mappings', 'rollback', 'commit'}]
        self.assertEqual(transaction_calls, ['bulk_insert_mappings', 'rollback', 'bulk_insert_mappings', 'commit'])

    def test_recovery_conflict_stops_after_three_attempts(self):
        conflict = sync.psycopg2.errors.SerializationFailure('canceling statement due to conflict with recovery')
        result, session = self.run_sync([conflict], [conflict], [conflict])
        self.assertEqual(result, {'status': 'error', 'message': str(conflict)})
        self.assertEqual(session.rollback.call_count, 3)
        session.query.assert_not_called()
        session.commit.assert_not_called()

    def test_empty_source_replaces_snapshot(self):
        result, session = self.run_sync([[]])
        self.assertEqual(result, {'status': 'success', 'count': 0})
        session.query.return_value.delete.assert_called_once_with(synchronize_session=False)
        session.bulk_insert_mappings.assert_not_called()
        session.commit.assert_called_once()
