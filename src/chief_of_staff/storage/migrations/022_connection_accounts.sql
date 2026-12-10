CREATE TABLE connection_accounts (
    id TEXT PRIMARY KEY,
    connection_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    binding TEXT NOT NULL,
    identity TEXT,
    principal TEXT,
    needs_reauth INTEGER NOT NULL DEFAULT 0,
    generation TEXT NOT NULL,
    legacy INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX connection_accounts_connection ON connection_accounts(connection_id);
CREATE TABLE adopted_connection_types (
    kind TEXT PRIMARY KEY
);
