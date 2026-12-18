CREATE TABLE IF NOT EXISTS annual_editions (
    series_id TEXT NOT NULL, edition_year INTEGER NOT NULL, project TEXT UNIQUE,
    PRIMARY KEY(series_id,edition_year)
);
CREATE TABLE IF NOT EXISTS record_changes (
    seq BIGINT PRIMARY KEY, batch TEXT NOT NULL, target TEXT NOT NULL, kind TEXT NOT NULL,
    action TEXT NOT NULL, version INTEGER NOT NULL, changed TEXT NOT NULL,
    UNIQUE(batch,target)
);
CREATE INDEX IF NOT EXISTS changes_target ON record_changes(target,seq);
CREATE INDEX IF NOT EXISTS changes_kind ON record_changes(kind,seq);
