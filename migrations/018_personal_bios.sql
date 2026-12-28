CREATE TABLE personal_bios (
    account TEXT PRIMARY KEY REFERENCES principals(id),
    revision INTEGER NOT NULL,
    fields_json TEXT NOT NULL
);
