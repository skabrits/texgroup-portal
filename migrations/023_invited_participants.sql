CREATE TABLE iam_invite_bindings (
    installation TEXT NOT NULL,
    member TEXT NOT NULL,
    iam_uuid TEXT NOT NULL,
    auth_pk TEXT NOT NULL,
    PRIMARY KEY (installation, member)
);

CREATE TABLE participant_accounts (
    ref TEXT PRIMARY KEY,
    account TEXT NOT NULL UNIQUE REFERENCES principals(id)
);

CREATE TABLE word_pending (
    draft TEXT NOT NULL REFERENCES word_drafts(id),
    ref TEXT NOT NULL,
    name TEXT NOT NULL,
    PRIMARY KEY (draft, ref)
);
CREATE INDEX ix_word_pending_person ON word_pending(ref);
