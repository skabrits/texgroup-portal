CREATE TABLE word_vault_archive (
    account TEXT NOT NULL REFERENCES personal_vaults(account) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    public_key TEXT NOT NULL,
    sealed TEXT NOT NULL,
    PRIMARY KEY (account, revision)
);
ALTER TABLE word_drafts ADD COLUMN archived_vault INTEGER;
