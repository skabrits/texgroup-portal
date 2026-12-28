CREATE TABLE IF NOT EXISTS room_key_grants (
    id TEXT PRIMARY KEY,
    room TEXT NOT NULL REFERENCES records(id),
    person TEXT NOT NULL REFERENCES principals(id),
    starts TEXT NOT NULL,
    ends TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 1,
    updated_by TEXT NOT NULL REFERENCES principals(id),
    updated TEXT NOT NULL,
    revoked TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_room_key_holder ON room_key_grants(room, person)
    WHERE revoked='';
CREATE INDEX IF NOT EXISTS ix_room_key_holder ON room_key_grants(person);
