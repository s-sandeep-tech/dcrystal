-- Run manually against the application's PostgreSQL database.
-- No rows are needed: users without a saved preference use their default sidebar.
CREATE TABLE IF NOT EXISTS user_sidebar_preferences (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    report_ids JSON NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL
);
