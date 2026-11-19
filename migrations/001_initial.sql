CREATE TABLE IF NOT EXISTS principals (
 id TEXT PRIMARY KEY, issuer TEXT NOT NULL, subject TEXT NOT NULL, auth_pk TEXT NOT NULL,
 name TEXT NOT NULL, groups_json TEXT NOT NULL, account_type TEXT NOT NULL,
 checked BIGINT NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1,
 telegram_id TEXT UNIQUE, UNIQUE (issuer,subject)
);
CREATE TABLE IF NOT EXISTS sessions (
 digest TEXT PRIMARY KEY, principal TEXT NOT NULL REFERENCES principals(id), expires BIGINT NOT NULL,
 channel TEXT NOT NULL, binding TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS challenges (
 digest TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL, expires BIGINT NOT NULL
);
CREATE TABLE IF NOT EXISTS records (
 id TEXT PRIMARY KEY, kind TEXT NOT NULL, owner TEXT NOT NULL, project TEXT NOT NULL,
 directions TEXT NOT NULL, title TEXT NOT NULL, status TEXT NOT NULL, version INTEGER NOT NULL,
 source TEXT NOT NULL DEFAULT '', data_json TEXT NOT NULL, updated TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_records_kind ON records(kind);
CREATE INDEX IF NOT EXISTS ix_records_project ON records(project,kind);
CREATE TABLE IF NOT EXISTS history (
 id TEXT PRIMARY KEY, target TEXT NOT NULL, version INTEGER NOT NULL, actor TEXT NOT NULL,
 at TEXT NOT NULL, data_json TEXT NOT NULL, UNIQUE(target,version)
);
CREATE TABLE IF NOT EXISTS audit (
 id TEXT PRIMARY KEY, at TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
 target TEXT NOT NULL, detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_audit_target ON audit(target);
CREATE TABLE IF NOT EXISTS outbox (
 id TEXT PRIMARY KEY, dedupe TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, target TEXT NOT NULL,
 body TEXT NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
 next_at BIGINT NOT NULL DEFAULT 0, lease BIGINT NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS receipts (
 domain TEXT NOT NULL, reference TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY(domain,reference)
);
CREATE TABLE IF NOT EXISTS external_keys (
 source TEXT NOT NULL, entity TEXT NOT NULL, external_id TEXT NOT NULL, target TEXT NOT NULL UNIQUE,
 PRIMARY KEY(source,entity,external_id)
);
CREATE TABLE IF NOT EXISTS topic_map (
 project TEXT NOT NULL, direction TEXT NOT NULL, chat TEXT NOT NULL, thread TEXT NOT NULL,
 PRIMARY KEY(project,direction), UNIQUE(chat,thread)
);
CREATE TABLE IF NOT EXISTS bot_messages (
 chat TEXT NOT NULL, message TEXT NOT NULL, target TEXT NOT NULL, direction TEXT NOT NULL,
 PRIMARY KEY(chat,message)
);
CREATE TABLE IF NOT EXISTS tokens (
 id TEXT PRIMARY KEY, digest TEXT UNIQUE NOT NULL, owner TEXT NOT NULL, name TEXT NOT NULL,
 scopes TEXT NOT NULL, created TEXT NOT NULL
);
