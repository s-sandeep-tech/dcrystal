import unittest
from unittest.mock import MagicMock, patch
from app.utils import sync_tasks


class PendingOrderStateSyncTests(unittest.TestCase):
    def test_external_state_fields_are_saved_in_snapshot(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchmany.side_effect = [[{'state_id': 27, 'state_name': ' Maharashtra '}], []]
        with patch.object(sync_tasks, 'get_external_db_connection', return_value=connection), \
             patch.object(sync_tasks, 'db') as database, \
             patch.object(sync_tasks, 'emit_sync_update'):
            result = sync_tasks.sync_pending_order_details_task()
            self.assertEqual(result['status'], 'success')
            records = database.session.bulk_insert_mappings.call_args.args[1]
            self.assertEqual(records[0]['state_id'], '27')
            self.assertEqual(records[0]['state_name'], 'Maharashtra')
            database.session.commit.assert_called_once()
