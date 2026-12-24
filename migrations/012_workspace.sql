UPDATE principals SET checked=0 WHERE iam_uuid<>'';

CREATE TABLE task_directions (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    groups_json TEXT NOT NULL,
    version INTEGER NOT NULL
);
INSERT INTO task_directions VALUES ('internal-support','Техподдержка','[]',1);

CREATE TABLE drive_entries (
    id TEXT PRIMARY KEY,
    parent TEXT NOT NULL,
    owner TEXT NOT NULL,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    readers TEXT NOT NULL,
    editors TEXT NOT NULL,
    removed INTEGER NOT NULL,
    version INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    updated TEXT NOT NULL
);
CREATE INDEX drive_parent ON drive_entries(parent);
CREATE TABLE drive_versions (
    entry TEXT NOT NULL REFERENCES drive_entries(id),
    revision INTEGER NOT NULL,
    author TEXT NOT NULL,
    created TEXT NOT NULL,
    blob TEXT NOT NULL,
    bytes BIGINT NOT NULL,
    PRIMARY KEY (entry, revision)
);
