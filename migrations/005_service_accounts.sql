CREATE TABLE IF NOT EXISTS service_accounts (
 principal TEXT PRIMARY KEY REFERENCES principals(id),
 assignments TEXT NOT NULL,
 version INTEGER NOT NULL
);
