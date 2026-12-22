CREATE TABLE IF NOT EXISTS telegram_private_topics (
    project TEXT NOT NULL,
    direction TEXT NOT NULL,
    person TEXT NOT NULL,
    chat TEXT NOT NULL,
    thread TEXT NOT NULL,
    PRIMARY KEY (project, direction, person, chat),
    UNIQUE (chat, thread)
);
