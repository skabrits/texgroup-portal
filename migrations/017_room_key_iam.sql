CREATE TABLE room_key_grants_v2 (
    id TEXT PRIMARY KEY,
    room TEXT NOT NULL REFERENCES records(id),
    person TEXT REFERENCES principals(id),
    iam_ref TEXT,
    recipient_name TEXT NOT NULL DEFAULT '',
    starts TEXT NOT NULL,
    ends TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 1,
    updated_by TEXT NOT NULL REFERENCES principals(id),
    updated TEXT NOT NULL DEFAULT '',
    revoked TEXT NOT NULL DEFAULT '',
    CHECK (person IS NOT NULL OR (iam_ref IS NOT NULL AND iam_ref<>'' AND recipient_name<>''))
);
INSERT INTO room_key_grants_v2(id, room, person, starts, ends, note, revision, updated_by, updated, revoked)
    SELECT id, room, person, starts, ends, note, revision, updated_by, updated, revoked
    FROM room_key_grants;
DROP TABLE room_key_grants;
ALTER TABLE room_key_grants_v2 RENAME TO room_key_grants;
CREATE UNIQUE INDEX ux_room_key_holder ON room_key_grants(room, person) WHERE revoked='';
CREATE UNIQUE INDEX ux_room_key_iam_holder ON room_key_grants(room, iam_ref) WHERE revoked='';
CREATE INDEX ix_room_key_holder ON room_key_grants(person);
CREATE INDEX ix_room_key_iam_holder ON room_key_grants(iam_ref);
