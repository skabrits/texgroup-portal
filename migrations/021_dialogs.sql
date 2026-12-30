CREATE TABLE IF NOT EXISTS agent_dialogs (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    rights TEXT NOT NULL,
    revision INTEGER NOT NULL,
    updated TEXT NOT NULL,
    title TEXT NOT NULL,
    state_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS agent_dialogs_owner ON agent_dialogs(owner, updated, id);
