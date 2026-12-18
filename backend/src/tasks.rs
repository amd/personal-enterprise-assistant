// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//! The existing task-list contract over the shared SQLite schema.

use chrono::{DateTime, Datelike, NaiveDate, NaiveDateTime, SecondsFormat, Timelike, Utc};
use rusqlite::{params, types::ValueRef, Connection, OptionalExtension, Row, TransactionBehavior};
use serde_json::{json, Map, Value};
use std::collections::HashMap;

// Keep evidence selection and ordering identical to api/routes/briefing.py.
const LIST_SQL: &str = r#"
WITH ranked AS (
    SELECT e.task_key, i.source, i.title, i.author, i.url, i.body,
           ROW_NUMBER() OVER (
               PARTITION BY e.task_key ORDER BY e.role DESC, i.last_seen_at DESC
           ) AS rn
      FROM task_evidence e JOIN items i ON i.item_key = e.item_key
), source_dates AS (
    SELECT e.task_key, json_group_array(i.created_at) AS created_at_json
      FROM task_evidence e JOIN items i ON i.item_key = e.item_key
     WHERE i.created_at IS NOT NULL AND trim(i.created_at) <> ''
     GROUP BY e.task_key
)
SELECT t.*, r.source AS ctx_source, r.title AS ctx_title,
       r.author AS ctx_author, r.url AS ctx_url, r.body AS ctx_body,
       EXISTS (SELECT 1 FROM task_reviews v WHERE v.task_key = t.task_key) AS has_review,
       d.created_at_json
  FROM tasks t
  LEFT JOIN ranked r ON r.task_key = t.task_key AND r.rn = 1
  LEFT JOIN source_dates d ON d.task_key = t.task_key
 WHERE t.status = ? AND t.suppressed = 0
 ORDER BY t.priority DESC, t.last_evidence_at DESC
"#;

pub fn list(
    conn: &Connection,
    status: &str,
    limit: i64,
    max_age_days: Option<i64>,
    now: DateTime<Utc>,
) -> rusqlite::Result<Vec<Value>> {
    let maximum = limit.clamp(1, 200) as usize;
    let mut statement = conn.prepare(LIST_SQL)?;
    let mut rows = statement.query([status])?;
    let mut tasks = Vec::new();
    while let Some(row) = rows.next()? {
        let dates: Option<String> = row.get("created_at_json")?;
        let first_seen = earliest_source_date(dates.as_deref());
        if let (Some(days), Some(first)) = (max_age_days, first_seen) {
            let age = now.signed_duration_since(first);
            // Compare quotient/remainder without constructing a possibly
            // overflowing Duration from an arbitrary query parameter.
            let seconds = age.num_seconds();
            let whole_days = seconds.div_euclid(86_400);
            if whole_days > days
                || (whole_days == days
                    && (seconds.rem_euclid(86_400) > 0 || age.subsec_nanos() > 0))
            {
                continue;
            }
        }
        tasks.push(serialize(row, first_seen)?);
        if tasks.len() == maximum {
            break;
        }
    }
    Ok(tasks)
}

pub fn list_for_cli(conn: &Connection, limit: i64, all: bool) -> rusqlite::Result<Vec<Value>> {
    let query = if all {
        "SELECT * FROM tasks ORDER BY status, priority DESC LIMIT ?"
    } else {
        "SELECT * FROM tasks WHERE status IN ('open','likely_done') AND suppressed=0 ORDER BY priority DESC,last_evidence_at DESC LIMIT ?"
    };
    conn.prepare(query)?.query_map([limit], bare)?.collect()
}

pub fn matching_keys(conn: &Connection, prefix: &str) -> rusqlite::Result<Vec<String>> {
    conn.prepare("SELECT task_key FROM tasks WHERE task_key LIKE ?")?
        .query_map([format!("{prefix}%")], |row| row.get(0))?
        .collect()
}

pub fn history(conn: &Connection, key: &str) -> rusqlite::Result<Vec<Value>> {
    conn.prepare(
        "SELECT field,old_value,new_value,actor,at FROM task_history WHERE task_key=? ORDER BY id",
    )?
    .query_map([key], object)?
    .collect()
}

fn earliest_source_date(serialized: Option<&str>) -> Option<DateTime<Utc>> {
    let Value::Array(dates) = serde_json::from_str(serialized?).ok()? else {
        return None;
    };
    dates
        .iter()
        .filter_map(Value::as_str)
        .filter_map(|value| parse_date(value.trim()))
        .min()
}

fn parse_date(value: &str) -> Option<DateTime<Utc>> {
    if let Ok(date) = DateTime::parse_from_rfc3339(value) {
        let utc = date.with_timezone(&Utc);
        return ((1..=9999).contains(&date.year()) && (1..=9999).contains(&utc.year()))
            .then_some(utc)
            .and_then(microsecond_date);
    }
    // parse_iso in the reference assumes UTC when the offset is absent.
    for format in ["%Y-%m-%dT%H:%M:%S%.f", "%Y-%m-%d %H:%M:%S%.f"] {
        if let Ok(date) = NaiveDateTime::parse_from_str(value, format) {
            return (1..=9999)
                .contains(&date.year())
                .then_some(date.and_utc())
                .and_then(microsecond_date);
        }
    }
    NaiveDate::parse_from_str(value, "%Y-%m-%d")
        .ok()?
        .and_hms_opt(0, 0, 0)
        .filter(|date| (1..=9999).contains(&date.year()))
        .map(|date| date.and_utc())
}

fn microsecond_date(date: DateTime<Utc>) -> Option<DateTime<Utc>> {
    // Python's datetime rejects leap seconds and truncates finer precision.
    if date.nanosecond() >= 1_000_000_000 {
        return None;
    }
    date.with_nanosecond(date.nanosecond() / 1_000 * 1_000)
}

fn bare(row: &Row<'_>) -> rusqlite::Result<Value> {
    let mut task = Map::new();
    for name in [
        "task_key",
        "cluster_key",
        "intent",
        "title",
        "detail",
        "rank_rationale",
        "status",
        "last_evidence_at",
    ] {
        task.insert(name.into(), json!(row.get::<_, String>(name)?));
    }
    for name in [
        "priority",
        "agent_priority",
        "suppressed",
        "title_locked",
        "detail_locked",
        "priority_locked",
        "due_locked",
    ] {
        task.insert(name.into(), json!(row.get::<_, i64>(name)?));
    }
    for name in ["due_at", "completed_at", "project_key"] {
        task.insert(name.into(), json!(row.get::<_, Option<String>>(name)?));
    }
    task.insert(
        "project_locked".into(),
        json!(row.get::<_, bool>("project_locked")?),
    );
    task.insert("first_seen_at".into(), Value::Null);
    task.insert("context".into(), Value::Null);
    task.insert("has_review".into(), json!(0));
    Ok(Value::Object(task))
}

fn serialize(row: &Row<'_>, first_seen: Option<DateTime<Utc>>) -> rusqlite::Result<Value> {
    let Value::Object(mut task) = bare(row)? else {
        unreachable!()
    };
    task.insert("has_review".into(), json!(row.get::<_, i64>("has_review")?));
    task.insert(
        "first_seen_at".into(),
        json!(first_seen.map(|date| date.to_rfc3339_opts(
            if date.timestamp_subsec_micros() == 0 {
                SecondsFormat::Secs
            } else {
                SecondsFormat::Micros
            },
            true,
        ))),
    );
    let source: Option<String> = row.get("ctx_source")?;
    let context = if let Some(source) = source {
        let body: Option<String> = row.get("ctx_body")?;
        let body = body.unwrap_or_default();
        let snippet: String = body
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" ")
            .chars()
            .take(120)
            .collect();
        json!({
            "source": source,
            "title": row.get::<_, String>("ctx_title")?,
            "author": row.get::<_, Option<String>>("ctx_author")?.unwrap_or_default(),
            "url": row.get::<_, Option<String>>("ctx_url")?.unwrap_or_default(),
            "snippet": snippet,
        })
    } else {
        Value::Null
    };
    task.insert("context".into(), context);
    Ok(Value::Object(task))
}

#[derive(Debug)]
pub enum TaskError {
    Invalid(String),
    Database(rusqlite::Error),
}

impl From<rusqlite::Error> for TaskError {
    fn from(error: rusqlite::Error) -> Self {
        Self::Database(error)
    }
}

pub enum Action {
    Status(String),
    Edit(String, Value),
    Unlock(String),
}

fn lock(field: &str) -> Option<&'static str> {
    match field {
        "title" => Some("title_locked"),
        "detail" => Some("detail_locked"),
        "priority" => Some("priority_locked"),
        "due_at" => Some("due_locked"),
        "project_key" => Some("project_locked"),
        _ => None,
    }
}

pub fn mutate(
    conn: &mut Connection,
    key: &str,
    action: Action,
    now: &str,
) -> Result<Option<Value>, TaskError> {
    match &action {
        Action::Status(status) if !["open", "done", "dismissed"].contains(&status.as_str()) => {
            return Err(TaskError::Invalid(
                "status must be one of ['dismissed', 'done', 'open']".into(),
            ));
        }
        Action::Edit(field, _) | Action::Unlock(field) if lock(field).is_none() => {
            return Err(TaskError::Invalid(
                "field must be one of ['detail', 'due_at', 'priority', 'project_key', 'title']"
                    .into(),
            ));
        }
        _ => {}
    }
    let transaction = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
    if let Action::Edit(field, value) = &action {
        if field == "project_key" {
            let exists = match value.as_str() {
                Some(project) => transaction
                    .query_row(
                        "SELECT 1 FROM projects WHERE project_key=?",
                        [project],
                        |_| Ok(()),
                    )
                    .optional()?
                    .is_some(),
                None => false,
            };
            if !exists {
                return Err(TaskError::Invalid(format!(
                    "{} is not a project.",
                    python_repr(value)
                )));
            }
        }
    }
    let existing = transaction
        .query_row("SELECT * FROM tasks WHERE task_key=?", [key], bare)
        .optional()?;
    let Some(existing) = existing else {
        return Ok(None);
    };
    let history: Option<(String, Value, Value)> = match action {
        Action::Status(status) => {
            let completed = if status == "done" { Some(now) } else { None };
            transaction.execute(
                "UPDATE tasks SET status=?, completed_at=?, user_touched_at=? WHERE task_key=?",
                params![status, completed, now, key],
            )?;
            Some(("status".into(), existing["status"].clone(), json!(status)))
        }
        Action::Edit(field, value) => {
            let snapshot = if field == "project_key" {
                "project_before_override = CASE WHEN project_locked = 0 THEN project_key ELSE project_before_override END, "
            } else {
                ""
            };
            // Both identifiers are chosen exclusively from lock's fixed field list.
            let sql = format!(
                "UPDATE tasks SET {snapshot}{field}=?, {}=1, user_touched_at=? WHERE task_key=?",
                lock(&field).unwrap()
            );
            transaction.execute(&sql, params![sql_value(&value)?, now, key])?;
            Some((field.clone(), existing[&field].clone(), value))
        }
        Action::Unlock(field) => {
            let restore = if field == "project_key" {
                ", project_key = CASE WHEN project_locked = 1 THEN project_before_override ELSE project_key END, project_before_override = NULL, project_basis = ''"
            } else {
                ""
            };
            transaction.execute(
                &format!(
                    "UPDATE tasks SET {}=0{restore} WHERE task_key=?",
                    lock(&field).unwrap()
                ),
                [key],
            )?;
            None
        }
    };
    if let Some((field, old, new)) = history {
        transaction.execute("INSERT INTO task_history (task_key,at,actor,field,old_value,new_value) VALUES (?,?,'user',?,?,?)", params![key, now, field, history_value(&old), history_value(&new)])?;
    }
    let task = transaction.query_row("SELECT * FROM tasks WHERE task_key=?", [key], bare)?;
    transaction.commit()?;
    Ok(Some(task))
}

fn python_repr(value: &Value) -> String {
    match value {
        Value::String(text) => format!("'{text}'"),
        Value::Null => "None".into(),
        _ => value.to_string(),
    }
}

fn history_value(value: &Value) -> Option<String> {
    match value {
        Value::Null => None,
        Value::String(text) => Some(text.clone()),
        Value::Bool(true) => Some("True".into()),
        Value::Bool(false) => Some("False".into()),
        _ => Some(value.to_string()),
    }
}

fn sql_value(value: &Value) -> Result<rusqlite::types::Value, TaskError> {
    use rusqlite::types::Value as Sql;
    Ok(match value {
        Value::Null => Sql::Null,
        Value::String(text) => Sql::Text(text.clone()),
        Value::Bool(value) => Sql::Integer(i64::from(*value)),
        Value::Number(number) => {
            if let Some(value) = number.as_i64() {
                Sql::Integer(value)
            } else if let Some(value) = number.as_f64() {
                Sql::Real(value)
            } else {
                return Err(TaskError::Invalid("Invalid numeric value.".into()));
            }
        }
        _ => return Err(TaskError::Database(rusqlite::Error::InvalidQuery)),
    })
}

fn object(row: &Row<'_>) -> rusqlite::Result<Value> {
    let mut values = Map::new();
    for (index, name) in row.as_ref().column_names().iter().enumerate() {
        let value = match row.get_ref(index)? {
            ValueRef::Null => Value::Null,
            ValueRef::Integer(value) => json!(value),
            ValueRef::Real(value) => json!(value),
            ValueRef::Text(value) => json!(String::from_utf8_lossy(value)),
            ValueRef::Blob(_) => {
                return Err(rusqlite::Error::InvalidColumnType(
                    index,
                    (*name).into(),
                    rusqlite::types::Type::Blob,
                ))
            }
        };
        values.insert((*name).into(), value);
    }
    Ok(Value::Object(values))
}

pub fn detail(conn: &Connection, key: &str) -> rusqlite::Result<Option<Value>> {
    let Some(task) = conn
        .query_row("SELECT * FROM tasks WHERE task_key=?", [key], bare)
        .optional()?
    else {
        return Ok(None);
    };
    let mut statement = conn.prepare("SELECT i.item_key,i.source,i.title,i.author,i.url,i.occurs_at,i.created_at,i.body,e.role,e.excerpt,i.signals_json,COALESCE(json_extract(i.raw_json,'$.cos_namespace'),'') AS namespace FROM task_evidence e JOIN items i ON i.item_key=e.item_key WHERE e.task_key=? ORDER BY e.role DESC,i.last_seen_at DESC")?;
    let items = statement
        .query_map([key], object)?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let mut evidence = Vec::new();
    let mut signals = Map::new();
    let mut chain: Option<Value> = None;
    let mut directories: HashMap<String, HashMap<String, Value>> = HashMap::new();
    for item in items {
        let text = |name: &str| item[name].as_str().unwrap_or("");
        let body = text("body").trim();
        let excerpt = text("excerpt").trim();
        evidence.push(json!({"item_key": item["item_key"],"source": item["source"],"title": item["title"],"author": text("author"),"url": text("url"),"occurs_at": if text("occurs_at").is_empty() { &item["created_at"] } else { &item["occurs_at"] },"role": item["role"],"excerpt": if excerpt.is_empty() { body } else { excerpt }.chars().take(280).collect::<String>()}));
        if let Ok(Value::Object(values)) = serde_json::from_str(text("signals_json")) {
            for (name, value) in values {
                if value.is_null() {
                    continue;
                }
                if name == "chain_distance" {
                    if signals
                        .get(&name)
                        .and_then(Value::as_i64)
                        .is_none_or(|old| value.as_i64().is_some_and(|new| new < old))
                    {
                        signals.insert(name, value);
                    }
                } else if truthy(&value) {
                    signals.insert(name, value);
                }
            }
        }
        if !text("author").is_empty() {
            let author = text("author").trim().to_lowercase();
            let namespace = text("namespace");
            if !directories.contains_key(namespace) {
                let members = conn.prepare("SELECT person,display_name,distance,relation FROM org_chain WHERE namespace=?")?.query_map([namespace], object)?.collect::<rusqlite::Result<Vec<_>>>()?;
                let mut directory = HashMap::new();
                for member in &members {
                    if let Some(name) = member["display_name"]
                        .as_str()
                        .filter(|name| !name.is_empty())
                    {
                        directory.insert(name.to_lowercase(), member.clone());
                    }
                }
                // The reference gives addresses precedence over display names.
                for member in members {
                    directory.insert(
                        member["person"].as_str().unwrap_or("").to_lowercase(),
                        member,
                    );
                }
                directories.insert(namespace.into(), directory);
            }
            if let Some(member) = directories[namespace].get(&author) {
                let relation = member["relation"].as_str().unwrap_or("");
                let distance = member["distance"].as_i64().unwrap_or(0);
                if relation != "self"
                    && chain
                        .as_ref()
                        .is_none_or(|old| distance < old["distance"].as_i64().unwrap_or(0))
                {
                    let name = member["display_name"]
                        .as_str()
                        .filter(|s| !s.is_empty())
                        .or(member["person"].as_str())
                        .unwrap_or("");
                    let described = match relation {
                        "manager" => "your manager",
                        "direct" => "reports to you",
                        "skip_manager" => "your skip-level",
                        "peer" => "on your team",
                        _ => "",
                    };
                    let phrase = if described.is_empty() {
                        name.into()
                    } else {
                        format!("{name}, {described}")
                    };
                    chain = Some(
                        json!({"name":name,"relation":relation,"distance":distance,"phrase":phrase}),
                    );
                }
            }
        }
    }
    let history = history(conn, key)?;
    let review = conn.query_row("SELECT repo,number,url,review_md,model,files,files_omitted,additions,deletions,created_at,updated_at FROM task_reviews WHERE task_key=?", [key], object).optional()?;
    Ok(Some(
        json!({"task":task,"evidence":evidence,"history":history,"signals":signals,"chain":chain,"review":review}),
    ))
}

fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(value) => *value,
        Value::Number(value) => value.as_f64() != Some(0.0),
        Value::String(value) => !value.is_empty(),
        Value::Array(value) => !value.is_empty(),
        Value::Object(value) => !value.is_empty(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn seeded() -> Connection {
        let mut conn = Connection::open_in_memory().unwrap();
        crate::storage::migrate(&mut conn).unwrap();
        conn.execute("INSERT INTO tasks (task_key,cluster_key,intent,title,created_run,created_at,last_agent_run,last_refreshed_at,last_evidence_at) VALUES ('key','cluster','review','Original','run','2026-11-18T09:00:00Z','run','2026-11-18T09:00:00Z','2026-11-18T09:00:00Z')", []).unwrap();
        conn
    }

    #[test]
    fn edits_lock_and_record_history_then_unlock() {
        let mut conn = seeded();
        let stamp = "2026-11-18T10:00:00Z";
        let task = mutate(
            &mut conn,
            "key",
            Action::Edit("title".into(), json!("Edited")),
            stamp,
        )
        .unwrap()
        .unwrap();
        assert_eq!(task["title"], "Edited");
        assert_eq!(task["title_locked"], 1);
        let data = detail(&conn, "key").unwrap().unwrap();
        assert_eq!(data["history"][0]["old_value"], "Original");
        assert_eq!(data["history"][0]["new_value"], "Edited");
        let task = mutate(&mut conn, "key", Action::Unlock("title".into()), stamp)
            .unwrap()
            .unwrap();
        assert_eq!(task["title"], "Edited");
        assert_eq!(task["title_locked"], 0);
    }

    #[test]
    fn completing_and_reopening_preserves_title() {
        let mut conn = seeded();
        let stamp = "2026-11-18T10:00:00Z";
        let task = mutate(&mut conn, "key", Action::Status("done".into()), stamp)
            .unwrap()
            .unwrap();
        assert_eq!(task["completed_at"], stamp);
        let task = mutate(&mut conn, "key", Action::Status("open".into()), stamp)
            .unwrap()
            .unwrap();
        assert_eq!(task["completed_at"], Value::Null);
        assert_eq!(task["title"], "Original");
    }

    #[test]
    fn unsupported_edits_and_missing_tasks_do_not_write() {
        let mut conn = seeded();
        assert!(mutate(
            &mut conn,
            "key",
            Action::Edit("status".into(), json!("done")),
            "now"
        )
        .is_err());
        assert!(
            mutate(&mut conn, "absent", Action::Status("done".into()), "now")
                .unwrap()
                .is_none()
        );
        assert_eq!(detail(&conn, "key").unwrap().unwrap()["history"], json!([]));
        assert!(matches!(
            mutate(
                &mut conn,
                "absent",
                Action::Edit("project_key".into(), json!("absent")),
                "now"
            ),
            Err(TaskError::Invalid(_))
        ));
    }

    #[test]
    fn cli_lists_likely_done_but_hides_completed_unless_requested() {
        let mut conn = seeded();
        assert_eq!(list_for_cli(&conn, 20, false).unwrap().len(), 1);
        assert_eq!(matching_keys(&conn, "ke").unwrap(), ["key"]);
        conn.execute("UPDATE tasks SET status='likely_done'", [])
            .unwrap();
        assert_eq!(list_for_cli(&conn, 20, false).unwrap().len(), 1);
        mutate(&mut conn, "key", Action::Status("done".into()), "now").unwrap();
        assert!(list_for_cli(&conn, 20, false).unwrap().is_empty());
        assert_eq!(list_for_cli(&conn, 20, true).unwrap().len(), 1);
        assert_eq!(history(&conn, "key").unwrap()[0]["new_value"], "done");
    }

    #[test]
    fn chain_matches_unicode_names_in_each_evidence_namespace() {
        let conn = seeded();
        conn.execute("INSERT INTO org_chain(namespace,person,display_name,distance,relation,refreshed_at) VALUES ('account','manager@example.test','Émilie Reed',1,'manager','now')", []).unwrap();
        for key in ["message1", "message2"] {
            conn.execute("INSERT INTO items(item_key,source,kind,external_id,cluster_key,title,author,content_hash,first_seen_run,last_seen_run,last_seen_at,raw_json) VALUES (?,'teams','message',?,'cluster','Title','ÉMILIE REED','hash','run','run','now','{\"cos_namespace\":\"account\"}')", [key, key]).unwrap();
            conn.execute("INSERT INTO task_evidence(task_key,item_key,first_run,last_run) VALUES ('key',?,'run','run')", [key]).unwrap();
        }
        let data = detail(&conn, "key").unwrap().unwrap();
        assert_eq!(data["evidence"].as_array().unwrap().len(), 2);
        assert_eq!(data["chain"]["name"], "Émilie Reed");
        assert_eq!(data["chain"]["phrase"], "Émilie Reed, your manager");
    }

    #[test]
    fn source_date_uses_instants_instead_of_lexical_order() {
        let first = earliest_source_date(Some(
            r#"["2026-11-18T09:00:00Z","2026-11-18T09:30:00+01:00",null,"bad"]"#,
        ));
        assert_eq!(first, parse_date("2026-11-18T08:30:00Z"));
    }

    #[test]
    fn missing_and_invalid_source_dates_stay_unknown() {
        for input in [
            None,
            Some("bad"),
            Some("{}"),
            Some("[]"),
            Some(r#"[null,42,"bad",""]"#),
        ] {
            assert_eq!(earliest_source_date(input), None);
        }
    }

    #[test]
    fn source_dates_without_offsets_use_utc() {
        assert_eq!(
            parse_date("2026-11-18T09:00:00"),
            parse_date("2026-11-18T09:00:00Z")
        );
        assert_eq!(parse_date("2026-11-18"), parse_date("2026-11-18T00:00:00Z"));
    }

    #[test]
    fn utc_overflow_of_a_valid_local_date_stays_unknown() {
        assert_eq!(parse_date("0001-01-01T00:00:00+14:00"), None);
        assert_eq!(parse_date("9999-12-31T23:59:59-14:00"), None);
    }

    #[test]
    fn source_dates_follow_reference_microsecond_precision() {
        assert_eq!(
            parse_date("2026-11-18T09:00:00.123456789Z"),
            parse_date("2026-11-18T09:00:00.123456Z")
        );
        assert_eq!(parse_date("2026-11-18T09:00:60Z"), None);
    }
}
