# Personal report sidebar

Open `/settings?tab=report-menu` (Settings → Customize Report Menu). Select reports, drag their handles or use the Up/Down buttons, and save. Search filters the available list without changing the selected order. The preview reflects the current draft; the real sidebar updates after saving. Cancel restores the saved draft. Reset to Default takes effect after Save Changes.

Preferences belong to the authenticated user's internal `users.id`. No preference row means the existing role-based sidebar; a saved empty list shows only the fixed Report Menu and Settings links. `/report-menu` remains the full authorized report directory. Saved preferences synchronize through the database on page load and when returning to a browser tab. Selection and ordering do not change role grants. Saved shortcuts are intersected with current report access, including route aliases, on every read.

The shared report catalog is `server/app/data/report_menu.json`. Add or edit reports there; both the report directory and personalization use it. Restart workers after catalog changes.

## Deployment

Run `server/scripts/create_user_sidebar_preferences.sql` manually against the application's PostgreSQL database before starting the updated workers:

```sql
CREATE TABLE IF NOT EXISTS user_sidebar_preferences (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    report_ids JSON NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL
);
```

No Python migration or setup script is required. No seed rows are needed; users without preferences retain their default sidebar. Existing preferences are preserved when the table already exists. The application supplies `updated_at` when saving preferences.

## Verification

From the repository root:

```sh
PYTHONPATH=server venv/bin/python -m unittest server/tests/test_sidebar_preferences.py server/tests/test_report_menu_access.py server/tests/test_sales_tsk_menu_rename.py -q
```

Browser verification used the actual application with a disposable local SQLite database. It covered selection, search, pointer drag-and-drop, arrow sorting, immediate sidebar updates, saved order after reload, Cancel, Reset to Default, a narrow layout, and the complete report directory.
