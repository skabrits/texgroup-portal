ALTER TABLE outbox ADD COLUMN position BIGINT NOT NULL DEFAULT 0;
CREATE INDEX IF NOT EXISTS ix_outbox_ready ON outbox(status,next_at,position);
