-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

-- Keep the mapping across removal and re-fetch. Each occurrence has its own external ID.
CREATE TABLE calendar_events (
    number INTEGER PRIMARY KEY AUTOINCREMENT,
    external_id TEXT NOT NULL UNIQUE,
    project_key TEXT REFERENCES projects(project_key) ON DELETE SET NULL,
    project_locked INTEGER NOT NULL DEFAULT 0,
    project_basis TEXT
);
INSERT INTO calendar_events(external_id)
SELECT DISTINCT external_id FROM items WHERE source = 'outlook_calendar' ORDER BY occurs_at;

CREATE TRIGGER calendar_event_insert AFTER INSERT ON items
WHEN NEW.source = 'outlook_calendar'
BEGIN
    INSERT INTO calendar_events(external_id) VALUES (NEW.external_id)
    ON CONFLICT(external_id) DO NOTHING;
END;
