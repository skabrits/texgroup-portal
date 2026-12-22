CREATE TABLE IF NOT EXISTS iam_state (
    id INTEGER PRIMARY KEY CHECK (id=1),
    installation TEXT NOT NULL,
    revision INTEGER NOT NULL,
    completed INTEGER NOT NULL,
    desired TEXT NOT NULL,
    published TEXT NOT NULL,
    observed TEXT NOT NULL,
    checked INTEGER NOT NULL,
    failure TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS iam_events (
    id TEXT PRIMARY KEY,
    stamp TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    label TEXT NOT NULL,
    revision INTEGER NOT NULL,
    fingerprint TEXT NOT NULL,
    detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS iam_events_recent ON iam_events(stamp,revision);
ALTER TABLE principals ADD COLUMN iam_uuid TEXT NOT NULL DEFAULT '';
