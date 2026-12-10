-- Cloud providers to clear after a disconnect, also across sidecar restarts.
CREATE TABLE gateway_runtime_routes (provider TEXT PRIMARY KEY);

CREATE TABLE gateway_legacy_owner (slot INTEGER PRIMARY KEY CHECK(slot=1), account_id TEXT NOT NULL);
