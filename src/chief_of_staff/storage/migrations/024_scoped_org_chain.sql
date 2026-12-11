-- Preserve pre-account directory entries for unnamespaced evidence.
ALTER TABLE org_chain RENAME TO legacy_org_chain;
CREATE TABLE org_chain (
    namespace    TEXT NOT NULL DEFAULT '',
    person       TEXT NOT NULL,
    display_name TEXT,
    distance     INTEGER NOT NULL,
    relation     TEXT NOT NULL,
    refreshed_at TEXT NOT NULL,
    PRIMARY KEY (namespace, person)
);
INSERT INTO org_chain (person, display_name, distance, relation, refreshed_at)
SELECT person, display_name, distance, relation, refreshed_at FROM legacy_org_chain;
DROP TABLE legacy_org_chain;
