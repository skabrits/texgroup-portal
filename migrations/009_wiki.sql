CREATE TABLE IF NOT EXISTS wiki_pages (
    id TEXT PRIMARY KEY,
    space TEXT NOT NULL CHECK (space IN ('guide','dev')),
    parent TEXT REFERENCES wiki_pages(id),
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    position INTEGER NOT NULL,
    version INTEGER NOT NULL,
    editor TEXT NOT NULL,
    updated TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS wiki_tree ON wiki_pages(space, parent, position);
