CREATE TABLE IF NOT EXISTS personal_fields (
    code TEXT PRIMARY KEY, label TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS personal_vaults (
    account TEXT PRIMARY KEY REFERENCES principals(id), revision INTEGER NOT NULL,
    public_key TEXT NOT NULL, sealed TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS word_templates (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, creator TEXT NOT NULL,
    source TEXT NOT NULL, fields TEXT NOT NULL, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS word_drafts (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, author TEXT NOT NULL REFERENCES principals(id),
    template TEXT NOT NULL REFERENCES word_templates(id), revision INTEGER NOT NULL,
    phase TEXT NOT NULL, body TEXT NOT NULL, binding TEXT NOT NULL, updated TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS word_author ON word_drafts(author,updated);
CREATE TABLE IF NOT EXISTS word_consents (
    draft TEXT NOT NULL REFERENCES word_drafts(id), account TEXT NOT NULL REFERENCES principals(id),
    decision TEXT NOT NULL, envelope TEXT NOT NULL, updated TEXT NOT NULL,
    PRIMARY KEY(draft,account)
);
CREATE INDEX IF NOT EXISTS consent_account ON word_consents(account,decision);
