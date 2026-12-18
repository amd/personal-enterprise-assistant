// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//! Persisted status facts for a service without an attached scheduler.

use axum::{extract::State, routing::get, Extension, Json, Router};
use chrono::{DateTime, LocalResult, Offset, SecondsFormat, TimeZone, Utc};
use chrono_tz::{GapInfo, Tz};
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Map, Value};
use std::path::PathBuf;

#[derive(Clone)]
pub struct StatusConfig {
    pub timezone: Tz,
    pub briefing_hour: u32,
    pub embedding_model: String,
    pub index_batch_limit: i64,
    pub index_on_sync: bool,
}

pub fn routes() -> Router<PathBuf> {
    Router::new().route("/status", get(status))
}

async fn status(
    State(path): State<PathBuf>,
    Extension(config): Extension<StatusConfig>,
    Extension(runtime): Extension<crate::sync::Runtime>,
) -> axum::response::Response {
    use axum::response::IntoResponse;
    let result = tokio::task::spawn_blocking(move || {
        let conn = crate::storage::open(&path)?;
        snapshot(&conn, &config, runtime.is_running(), Utc::now())
    })
    .await;
    match result {
        Ok(Ok(value)) => Json(value).into_response(),
        _ => crate::server_error(),
    }
}

fn stored_first_sync(conn: &Connection) -> rusqlite::Result<bool> {
    let value = conn
        .query_row(
            "SELECT value_json FROM settings WHERE key='sync.first_started'",
            [],
            |row| row.get::<_, String>(0),
        )
        .optional()?;
    Ok(value
        .and_then(|value| serde_json::from_str::<Value>(&value).ok())
        .and_then(|value| value.as_str().map(|text| !text.is_empty()))
        .unwrap_or(false))
}

pub fn mark_first_sync_started(conn: &Connection) -> rusqlite::Result<()> {
    let now = Utc::now().to_rfc3339_opts(SecondsFormat::Micros, true);
    conn.execute(
        "INSERT INTO settings(key,value_json,updated_at) VALUES ('sync.first_started',?,?)
         ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json,updated_at=excluded.updated_at
         WHERE CASE WHEN json_valid(settings.value_json)
                    THEN json_type(settings.value_json) != 'text' OR json_extract(settings.value_json,'$') = ''
                    ELSE 1 END",
        params![json!(now).to_string(), now],
    )?;
    Ok(())
}

pub fn first_sync_started(conn: &Connection) -> rusqlite::Result<bool> {
    if stored_first_sync(conn)? {
        return Ok(true);
    }
    let existing = conn.query_row(
        "SELECT EXISTS (SELECT 1 FROM runs) OR EXISTS (SELECT 1 FROM briefings)",
        [],
        |row| row.get::<_, bool>(0),
    )?;
    if existing {
        mark_first_sync_started(conn)?;
    }
    Ok(existing)
}

fn briefing_due(
    conn: &Connection,
    config: &StatusConfig,
    now: DateTime<Utc>,
) -> rusqlite::Result<bool> {
    let local = now.with_timezone(&config.timezone);
    let target = local
        .date_naive()
        .and_hms_opt(config.briefing_hour, 0, 0)
        .ok_or(rusqlite::Error::InvalidQuery)?;
    let current_second_fold = matches!(
        config.timezone.from_local_datetime(&local.naive_local()),
        LocalResult::Ambiguous(_,second) if local == second
    );
    let target_utc = match config.timezone.from_local_datetime(&target) {
        LocalResult::Single(moment) => moment.with_timezone(&Utc),
        // datetime.replace preserves the current fold through the repeated hour.
        LocalResult::Ambiguous(first, second) => {
            if current_second_fold { second } else { first }.with_timezone(&Utc)
        }
        // Python ZoneInfo uses the offset before a spring-forward gap for fold=0.
        LocalResult::None => {
            let (_, offset) = GapInfo::new(&target, &config.timezone)
                .and_then(|gap| gap.begin)
                .ok_or(rusqlite::Error::InvalidQuery)?;
            offset
                .fix()
                .from_local_datetime(&target)
                .single()
                .ok_or(rusqlite::Error::InvalidQuery)?
                .with_timezone(&Utc)
        }
    };
    if local.naive_local() < target {
        return Ok(false);
    }
    let last: Option<String> =
        conn.query_row("SELECT MAX(created_at) FROM briefings", [], |row| {
            row.get(0)
        })?;
    let last = last.as_deref().and_then(crate::tasks::parse_date);
    Ok(last.is_none_or(|last| last < target_utc))
}

fn snapshot(
    conn: &Connection,
    config: &StatusConfig,
    sync_running: bool,
    now: DateTime<Utc>,
) -> rusqlite::Result<Value> {
    let mut counts = Map::new();
    for (name, query) in [
        ("items", "SELECT COUNT(*) FROM items"),
        ("tasks", "SELECT COUNT(*) FROM tasks"),
        ("runs", "SELECT COUNT(*) FROM runs"),
        ("briefings", "SELECT COUNT(*) FROM briefings"),
        (
            "calendar_proposals",
            "SELECT COUNT(*) FROM calendar_proposals",
        ),
    ] {
        counts.insert(
            name.into(),
            json!(conn.query_row(query, [], |row| row.get::<_, i64>(0))?),
        );
    }
    let total = counts["items"].clone();
    let embedded: i64 = conn.query_row(
        "SELECT COUNT(DISTINCT v.item_key) FROM items i JOIN item_vectors v ON v.item_key=i.item_key
         WHERE v.model=? AND v.content_hash IS i.content_hash",
        [&config.embedding_model],
        |row| row.get(0),
    )?;
    Ok(json!({
        "version":env!("CARGO_PKG_VERSION"),"timezone":config.timezone.to_string(),"briefing_hour":config.briefing_hour,
        "scheduler_running":false,"sync_running":sync_running,"next_briefing":"",
        "briefing_due":briefing_due(conn,config,now)?,"first_sync_started":first_sync_started(conn)?,"counts":counts,
        "index":{"embedded":embedded,"total":total,"model":config.embedding_model,"batch_limit":config.index_batch_limit,"on_sync":config.index_on_sync}
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn database() -> Connection {
        let mut conn = Connection::open_in_memory().unwrap();
        crate::storage::migrate(&mut conn).unwrap();
        conn
    }

    fn configuration() -> StatusConfig {
        StatusConfig {
            timezone: chrono_tz::UTC,
            briefing_hour: 7,
            embedding_model: "model".into(),
            index_batch_limit: 500,
            index_on_sync: true,
        }
    }

    #[test]
    fn fresh_store_waits_for_first_sync_and_marker_is_idempotent() {
        let conn = database();
        assert!(!first_sync_started(&conn).unwrap());
        mark_first_sync_started(&conn).unwrap();
        let original: String = conn
            .query_row(
                "SELECT value_json FROM settings WHERE key='sync.first_started'",
                [],
                |row| row.get(0),
            )
            .unwrap();
        mark_first_sync_started(&conn).unwrap();
        assert!(first_sync_started(&conn).unwrap());
        assert_eq!(
            conn.query_row(
                "SELECT value_json FROM settings WHERE key='sync.first_started'",
                [],
                |row| row.get::<_, String>(0)
            )
            .unwrap(),
            original
        );
    }

    #[test]
    fn existing_run_lazily_marks_first_sync() {
        let conn = database();
        conn.execute("INSERT INTO runs(run_id,trigger,started_at,window_start,window_end,lookback_hours) VALUES ('existing','manual','now','now','now',8)",[]).unwrap();
        assert!(first_sync_started(&conn).unwrap());
        assert!(conn
            .prepare("SELECT 1 FROM settings WHERE key='sync.first_started'")
            .unwrap()
            .exists([])
            .unwrap());
    }

    #[test]
    fn invalid_markers_are_repaired_without_overwriting_a_valid_first_stamp() {
        let conn = database();
        for value in ["null", "{}", "42", "not json", "\"\""] {
            conn.execute("INSERT INTO settings(key,value_json,updated_at) VALUES ('sync.first_started',?,'old') ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",[value]).unwrap();
            assert!(!first_sync_started(&conn).unwrap());
            mark_first_sync_started(&conn).unwrap();
            assert!(first_sync_started(&conn).unwrap());
        }
    }

    #[test]
    fn vector_coverage_counts_current_items_instead_of_chunks() {
        let conn = database();
        conn.execute("INSERT INTO items(item_key,source,kind,external_id,cluster_key,title,content_hash,first_seen_run,last_seen_run,last_seen_at) VALUES ('item','outlook_mail','message','message','cluster','Title','current','run','run','now')",[]).unwrap();
        for chunk in 0..2 {
            conn.execute("INSERT INTO item_vectors(item_key,chunk_index,model,dim,vec,content_hash,built_at) VALUES ('item',?,'model',1,X'00000000','current','now')",[chunk]).unwrap();
        }
        let mut config = configuration();
        let report = snapshot(&conn, &config, false, Utc::now()).unwrap();
        assert_eq!(report["index"]["embedded"], 1);
        assert_eq!(report["index"]["total"], 1);
        config.embedding_model = "other-model".into();
        assert_eq!(
            snapshot(&conn, &config, false, Utc::now()).unwrap()["index"]["embedded"],
            0
        );
        conn.execute("UPDATE items SET content_hash='changed'", [])
            .unwrap();
        config.embedding_model = "model".into();
        assert_eq!(
            snapshot(&conn, &config, false, Utc::now()).unwrap()["index"]["embedded"],
            0
        );
    }

    #[test]
    fn briefing_due_uses_the_configured_timezone() {
        let conn = database();
        let mut config = configuration();
        config.timezone = chrono_tz::America::New_York;
        for (time, due) in [
            ("2026-11-18T11:59:59Z", false),
            ("2026-11-18T12:00:00Z", true),
        ] {
            let now = DateTime::parse_from_rfc3339(time)
                .unwrap()
                .with_timezone(&Utc);
            assert_eq!(briefing_due(&conn, &config, now).unwrap(), due);
        }
    }

    #[test]
    fn repeated_hour_preserves_the_current_fold_for_the_scheduled_time() {
        let conn = database();
        let mut config = configuration();
        config.timezone = chrono_tz::America::New_York;
        config.briefing_hour = 1;
        conn.execute("INSERT INTO runs(run_id,trigger,started_at,window_start,window_end,lookback_hours) VALUES ('existing','manual','now','now','now',8)",[]).unwrap();
        conn.execute("INSERT INTO briefings(briefing_id,run_id,created_at,local_date,headline,narrative_md) VALUES ('brief','existing','2026-11-01T05:30:00Z','2026-11-01','Headline','Narrative')",[]).unwrap();
        let first_fold = DateTime::parse_from_rfc3339("2026-11-01T05:45:00Z")
            .unwrap()
            .with_timezone(&Utc);
        let second_fold = DateTime::parse_from_rfc3339("2026-11-01T06:30:00Z")
            .unwrap()
            .with_timezone(&Utc);
        assert!(!briefing_due(&conn, &config, first_fold).unwrap());
        assert!(briefing_due(&conn, &config, second_fold).unwrap());
    }

    #[test]
    fn due_time_and_counts_come_from_clock_and_store() {
        let conn = database();
        let config = configuration();
        let before = DateTime::parse_from_rfc3339("2026-11-18T06:59:59Z")
            .unwrap()
            .with_timezone(&Utc);
        let after = DateTime::parse_from_rfc3339("2026-11-18T07:00:00Z")
            .unwrap()
            .with_timezone(&Utc);
        assert_eq!(
            snapshot(&conn, &config, false, before).unwrap()["briefing_due"],
            false
        );
        let report = snapshot(&conn, &config, true, after).unwrap();
        assert_eq!(report["briefing_due"], true);
        assert_eq!(report["sync_running"], true);
        assert_eq!(
            report["counts"],
            json!({"items":0,"tasks":0,"runs":0,"briefings":0,"calendar_proposals":0})
        );
        assert_eq!(
            report["index"],
            json!({"embedded":0,"total":0,"model":"model","batch_limit":500,"on_sync":true})
        );
        conn.execute("INSERT INTO runs(run_id,trigger,started_at,window_start,window_end,lookback_hours) VALUES ('existing','manual','now','now','now',8)",[]).unwrap();
        conn.execute("INSERT INTO briefings(briefing_id,run_id,created_at,local_date,headline,narrative_md) VALUES ('brief','existing','2026-11-18T07:00:00Z','2026-11-18','Headline','Narrative')",[]).unwrap();
        let report = snapshot(&conn, &config, false, after).unwrap();
        assert_eq!(report["counts"]["runs"], 1);
        assert_eq!(report["counts"]["briefings"], 1);
        assert_eq!(report["briefing_due"], false);
    }
}
