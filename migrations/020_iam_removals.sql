CREATE TABLE iam_removals (
    person TEXT PRIMARY KEY,
    actor TEXT NOT NULL,
    plan TEXT NOT NULL,
    phase TEXT NOT NULL CHECK (phase IN ('waiting','detaching','files','blocked')),
    target TEXT NOT NULL,
    error TEXT NOT NULL DEFAULT ''
);
