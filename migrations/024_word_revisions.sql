CREATE TABLE IF NOT EXISTS word_template_revisions (
    previous_id TEXT PRIMARY KEY REFERENCES word_templates(id),
    next_id TEXT NOT NULL UNIQUE REFERENCES word_templates(id)
);
