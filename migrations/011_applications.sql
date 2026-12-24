CREATE TABLE IF NOT EXISTS iam_applications (
    slug TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    origin TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL,
    actions TEXT NOT NULL,
    enabled INTEGER NOT NULL,
    version INTEGER NOT NULL,
    key_digest TEXT NOT NULL
);
