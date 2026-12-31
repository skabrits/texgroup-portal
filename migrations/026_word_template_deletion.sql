ALTER TABLE word_templates ADD COLUMN deleted INTEGER NOT NULL DEFAULT 0;
CREATE INDEX IF NOT EXISTS word_draft_template ON word_drafts(template);
