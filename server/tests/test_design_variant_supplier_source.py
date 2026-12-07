import pickle
import re
import sqlite3
from contextlib import contextmanager
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID

from app.utils import design_variant_supplier_source as source


def uid(number):
    return str(UUID(int=number))


class MappingSourceTests(unittest.TestCase):
    def connection(self, keys, rows, commit_errors=None, upper=100):
        keys = [[(uid(row[0]),) for row in page] for page in keys]
        conn = MagicMock()
        plain = MagicMock()
        plain.fetchone.return_value = (uid(upper),)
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
        emit = MagicMock()
        with tempfile.TemporaryFile() as buffer, \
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
        with tempfile.TemporaryFile() as buffer, \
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

    def test_queries_use_only_granted_view_and_distinct_uuid_boundaries(self):
        conn, plain, data = self.connection([[(1,), (2,)], []], [[{'v': 'row'}], []])
        self.run_fetch([conn])
        statements = [c.args[0] for c in plain.execute.call_args_list + data.execute.call_args_list]
        reads = [s for s in statements if not s.startswith('SET LOCAL')]
        self.assertTrue(reads)
        for query in reads:
            self.assertIn('FROM ext_view.vw_design_variant_supplier_mapping', query)
            self.assertNotIn('pg_', query)
            self.assertNotIn('JOIN ', query)
        key_reads = [q for q in reads if 'LIMIT %(limit)s' in q]
        self.assertTrue(all('SELECT DISTINCT design_uid' in q for q in key_reads))

    def test_null_design_uid_fails_instead_of_silently_omitting_rows(self):
        conn, plain, _ = self.connection([], [])
        plain.fetchone.return_value = (None,)
        with tempfile.TemporaryFile() as buffer, \
             patch.object(source.time, 'sleep'), \
             patch.object(source.logger, 'exception'):
            with self.assertRaisesRegex(RuntimeError, 'requires non-null design_uid'):
                source.fetch_mapping_batches(lambda: conn, buffer, MagicMock(), max_attempts=1)
        conn.close.assert_called_once()

    def test_view_queries_preserve_duplicate_uuid_rows_across_pages(self):
        # Execute the actual view SELECTs, translating only parameter syntax.
        raw = sqlite3.connect(':memory:')
        self.addCleanup(raw.close)
        raw.execute("ATTACH DATABASE ':memory:' AS ext_view")
        columns = ['make', 'collection', 'classification', 'division', 'group', 'section',
                   'purity', 'party', 'status', 'make_owner', 'classification_owner',
                   'collection_owner', 'average_delivery_days', 'design_uid', 'design_no', 'design_name']
        definition = ', '.join(f'"{column}" TEXT' for column in columns)
        raw.execute(f'CREATE TABLE ext_view.test_rows ({definition})')
        raw.execute('CREATE VIEW ext_view.vw_design_variant_supplier_mapping AS SELECT * FROM test_rows')
        expected = []
        for number, count in [(1, 4), (2, 3), (3, 1)]:
            for index in range(count):
                name = f'{number}-{index}'
                expected.append(name)
                raw.execute('INSERT INTO ext_view.test_rows (design_uid, design_name) VALUES (?, ?)',
                            (uid(number), name))
        raw.commit()

        class Cursor:
            def __init__(self, dictionaries):
                self.cursor = raw.cursor()
                self.dictionaries = dictionaries

            def execute(self, query, parameters=None):
                if query.startswith('SET LOCAL'):
                    return
                query = re.sub(r'%\((\w+)\)s', r':\1', query)
                self.cursor.execute(query, parameters or {})

            def fetchone(self):
                return self.cursor.fetchone()

            def fetchall(self):
                return self.cursor.fetchall()

            def fetchmany(self, size):
                rows = self.cursor.fetchmany(size)
                if self.dictionaries:
                    names = [item[0] for item in self.cursor.description]
                    return [dict(zip(names, row)) for row in rows]
                return rows

        class Connection:
            commits = 0

            def set_session(self, **kwargs):
                pass

            @contextmanager
            def cursor(self, **kwargs):
                cursor = Cursor(bool(kwargs.get('name')))
                try:
                    yield cursor
                finally:
                    cursor.cursor.close()

            def commit(self):
                raw.commit()
                self.commits += 1

            def close(self):
                raw.close()

        connection = Connection()
        with tempfile.TemporaryFile() as buffer:
            count = source.fetch_mapping_batches(lambda: connection, buffer, MagicMock(), batch_size=2)
            buffer.seek(0)
            names = []
            while True:
                try:
                    names.extend(row['design_name'] for row in pickle.load(buffer))
                except EOFError:
                    break
        self.assertEqual(count, 8)
        self.assertEqual(sorted(names), sorted(expected))
        self.assertEqual(connection.commits, 3)  # Two pages plus the terminal empty page.
