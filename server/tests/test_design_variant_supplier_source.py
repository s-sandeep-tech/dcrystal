import pickle
import tempfile
import unittest
from datetime import date, datetime
from unittest.mock import MagicMock, patch
from uuid import UUID

from psycopg2 import sql

from app.utils import design_variant_supplier_source as source


def uid(number):
    return str(UUID(int=number))


class MappingSourceTests(unittest.TestCase):
    def connection(self, keys, rows, commit_errors=None, upper=100):
        keys = [[(uid(row[0]),) for row in page] for page in keys]
        conn = MagicMock()
        plain = MagicMock()
        plain.fetchone.return_value = (uid(upper), datetime(2026, 12, 7), date(2026, 12, 7))
        plain.fetchall.side_effect = keys
        data = MagicMock()
        data.fetchmany.side_effect = rows
        conn.cursor.side_effect = lambda *args, **kwargs: self.context(data if kwargs.get('name') else plain)
        if commit_errors:
            conn.commit.side_effect = commit_errors
        return conn, plain, data

    def context(self, cursor):
        context = MagicMock()
        context.__enter__.return_value = cursor
        return context

    def run_fetch(self, connections, batch_size=2):
        plan = (sql.Identifier('crystal', 'design'), sql.Identifier('uid'), sql.SQL('SELECT page'))
        emit = MagicMock()
        with tempfile.TemporaryFile() as buffer, \
             patch.object(source, '_source_plan', return_value=plan), \
             patch.object(source.time, 'sleep') as sleep, \
             patch.object(source.logger, 'exception'):
            connect = MagicMock(side_effect=connections)
            result = source.fetch_mapping_batches(connect, buffer, emit, batch_size=batch_size)
            buffer.seek(0)
            pages = []
            while True:
                try:
                    pages.append(pickle.load(buffer))
                except EOFError:
                    break
        for conn in connections:
            conn.close.assert_called_once()
        return result, pages, connect, sleep

    def test_each_page_commits_and_keeps_all_joined_rows(self):
        # Two designs can produce more than two joined supplier/variant rows.
        conn, plain, data = self.connection(
            [[(1,), (2,)], [(3,)], []],
            [[{'v': 1}, {'v': 2}], [{'v': 3}], [], [{'v': 4}], []],
        )
        count, pages, _, sleep = self.run_fetch([conn])
        self.assertEqual(count, 4)
        self.assertEqual([r['v'] for p in pages for r in p], [1, 2, 3, 4])
        self.assertEqual(conn.commit.call_count, 3)
        conn.set_session.assert_called_once_with(readonly=True, autocommit=False, isolation_level='REPEATABLE READ')
        params = [c.args[1] for c in data.execute.call_args_list]
        self.assertEqual([(p['first'], p['through']) for p in params], [(uid(1), uid(2)), (uid(3), uid(3))])
        self.assertEqual(params[0]['as_of'], params[1]['as_of'])
        sleep.assert_not_called()

    def test_disconnect_retains_previous_page_and_truncates_partial_page(self):
        first, _, _ = self.connection([[(1,), (2,)], [(3,), (4,)]],
            [[{'v': 'kept'}], [], [{'v': 'partial'}], RuntimeError('SSL closed')])
        second, plain, data = self.connection([[(3,), (4,)], []], [[{'v': 'retried'}], []])
        count, pages, connect, sleep = self.run_fetch([first, second])
        self.assertEqual(count, 2)
        self.assertEqual(pages, [[{'v': 'kept'}], [{'v': 'retried'}]])
        self.assertEqual(connect.call_count, 2)
        sleep.assert_called_once_with(5)
        self.assertEqual(data.execute.call_args.args[1]['first'], uid(3))
        key_params = [c.args[1] for c in plain.execute.call_args_list if len(c.args) == 2]
        self.assertEqual(key_params[0], {'after': uid(2), 'upper': uid(100), 'limit': 2})

    def test_commit_failure_does_not_advance_checkpoint(self):
        first, _, _ = self.connection([[(1,)]], [[{'v': 'discarded'}], []], [RuntimeError('commit disconnected')])
        second, _, data = self.connection([[(1,)], []], [[{'v': 'saved'}], []])
        count, pages, _, _ = self.run_fetch([first, second])
        self.assertEqual(count, 1)
        self.assertEqual(pages, [[{'v': 'saved'}]])
        self.assertEqual(data.execute.call_args.args[1]['first'], uid(1))

    def test_zero_output_page_still_advances_past_designs_without_mappings(self):
        conn, _, data = self.connection([[(0,), (2,)], [(3,)], []], [[], [{'v': 'included'}], []])
        count, pages, _, _ = self.run_fetch([conn])
        self.assertEqual(count, 1)
        self.assertEqual(pages, [[{'v': 'included'}]])
        params = [c.args[1] for c in data.execute.call_args_list]
        self.assertEqual([(p['first'], p['through']) for p in params], [(uid(0), uid(2)), (uid(3), uid(3))])

    def test_tenth_attempt_can_succeed_without_restart(self):
        failures = [self.connection([[(1,)]], [RuntimeError('recovery conflict')])[0] for _ in range(9)]
        success, _, _ = self.connection([[(1,)], []], [[{'v': 'success'}], []])
        count, pages, _, sleep = self.run_fetch(failures + [success])
        self.assertEqual(count, 1)
        self.assertEqual(pages, [[{'v': 'success'}]])
        self.assertEqual(sleep.call_count, 9)

    def test_exhaustion_is_bounded_and_leaves_only_completed_pages(self):
        first, _, _ = self.connection([[(1,)], [(2,)]],
            [[{'v': 'kept'}], [], [{'v': 'partial'}], RuntimeError('disconnected')])
        failures = [self.connection([[(2,)]], [RuntimeError('disconnected')])[0] for _ in range(9)]
        connections = [first] + failures
        plan = (sql.Identifier('design'), sql.Identifier('uid'), sql.SQL('SELECT page'))
        with tempfile.TemporaryFile() as buffer, \
             patch.object(source, '_source_plan', return_value=plan), \
             patch.object(source.time, 'sleep') as sleep, \
             patch.object(source.logger, 'exception'):
            connect = MagicMock(side_effect=connections)
            with self.assertRaisesRegex(RuntimeError, f'Batch 2 failed after 10 attempts; last completed design_uid={uid(1)}'):
                source.fetch_mapping_batches(connect, buffer, MagicMock())
            buffer.seek(0)
            self.assertEqual(pickle.load(buffer), [{'v': 'kept'}])
            self.assertEqual(buffer.read(), b'')
            self.assertEqual(connect.call_count, 10)
            self.assertEqual(sleep.call_count, 9)
        for conn in connections:
            conn.close.assert_called_once()

    def test_empty_table_commits_and_returns_zero(self):
        conn, plain, _ = self.connection([], [])
        plain.fetchone.return_value = None
        result, pages, _, _ = self.run_fetch([conn])
        self.assertEqual((result, pages), (0, []))
        conn.commit.assert_called_once()

    def test_plan_qualifies_every_source_relation_from_view_dependencies(self):
        names = ['design_variant_supplier_mapping', 'allocation_info', 'identity_user', 'design',
                 'vw_hierarchy_definition_data', 'hierarchy_master', 'design_variant', 'purity',
                 'supplier', 'collection_owner_config', 'collection_delivery_days_config']
        cursor = MagicMock()
        cursor.fetchall.return_value = [('source_schema', n, i) for i, n in enumerate(names)]
        table, key, query = source._source_plan(cursor)
        self.assertEqual(table, sql.Identifier('source_schema', 'design'))
        self.assertEqual(key, sql.Identifier('uid'))
        cursor.execute.assert_called_once()
        cursor.fetchone.assert_not_called()
        self.assertIsInstance(query, sql.Composed)
        self.assertIn(repr(sql.Identifier('crystal', 'design_variant_supplier_mapping')), repr(query))
        for name in names[1:]:
            self.assertIn(repr(sql.Identifier('source_schema', name)), repr(query))
