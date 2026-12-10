-- Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
-- SPDX-License-Identifier: MIT

-- Which model actually served each task tag, last time one ran.
--
-- The application never names a concrete model: every call goes to
-- `user.cos-router` carrying a tag, and Lemonade dispatches. That is what makes
-- "each task type has a fixed model assignment" true by construction -- but it
-- also means the configured assignment and the model that *ran* are two
-- different facts, and only the first one was observable.
--
-- The router already computes the second: every completion carries `route_to`,
-- `matched_rule` and `default_used` from Lemonade's route trace. It was emitted
-- on the event bus and then lost, because `events.emit` is a no-op when nothing
-- is subscribed -- so a CLI sync recorded nothing at all, and even an attached
-- UI only saw it go past. This table writes it down.
--
-- `default_used` is the one that matters. A `rank` call that fell through to
-- the policy's default model returns a perfectly plausible answer from the
-- wrong model, with no error anywhere. Storing it turns "each task runs on its
-- assigned model" from an assertion into something the UI can show.
--
-- One row per tag, upserted: this is "last used", not a log. The tag vocabulary
-- is closed (config.Tag), so the table is bounded at its size forever and needs
-- no retention job.

CREATE TABLE model_routes (
  tag          TEXT PRIMARY KEY,

  -- Lemonade's answer, straight from the route trace.
  route_to     TEXT NOT NULL,
  matched_rule TEXT NOT NULL DEFAULT '',
  default_used INTEGER NOT NULL DEFAULT 0,

  at           TEXT NOT NULL
);
