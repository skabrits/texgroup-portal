CREATE TABLE onboarding (
    account TEXT PRIMARY KEY REFERENCES principals(id),
    first_session TEXT REFERENCES sessions(digest) ON DELETE SET NULL
);
INSERT INTO onboarding(account) SELECT id FROM principals;
