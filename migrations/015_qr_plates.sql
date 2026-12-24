CREATE TABLE IF NOT EXISTS equipment_qr (
    code TEXT PRIMARY KEY,
    item TEXT NOT NULL,
    instance TEXT NOT NULL,
    UNIQUE(item, instance)
);
CREATE TABLE IF NOT EXISTS qr_orders (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    created BIGINT NOT NULL,
    quantity INTEGER NOT NULL,
    status TEXT NOT NULL,
    file_id BIGINT,
    run_id BIGINT,
    detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS qr_orders_owner ON qr_orders(owner, created);
