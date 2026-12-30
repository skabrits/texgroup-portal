CREATE TABLE pending_bios (
    account TEXT PRIMARY KEY CHECK (substr(account, 1, 4) = 'iam-'),
    revision INTEGER NOT NULL,
    fields_json TEXT NOT NULL
);

CREATE VIEW participant_bios AS
    SELECT account, revision, fields_json FROM personal_bios
    UNION ALL
    SELECT account, revision, fields_json FROM pending_bios;
