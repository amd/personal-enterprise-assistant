// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

use axum::{
    body::Bytes,
    extract::{Path, State},
    http::StatusCode,
    response::{IntoResponse, Response},
    routing::{get, post, put},
    Json, Router,
};
use rusqlite::{params, Connection, OptionalExtension, Row, TransactionBehavior};
use serde_json::{json, Value};
use std::{collections::HashSet, path::PathBuf};
use unicode_casefold::UnicodeCaseFold;

const SELECT: &str = "SELECT p.*, (SELECT COUNT(*) FROM tasks t WHERE t.project_key=p.project_key AND t.status IN ('open','likely_done') AND t.suppressed=0) AS open_task_count FROM projects p";

#[derive(Debug)]
enum ProjectError {
    Refused(StatusCode, String),
    Database(rusqlite::Error),
}
impl From<rusqlite::Error> for ProjectError {
    fn from(error: rusqlite::Error) -> Self {
        Self::Database(error)
    }
}

enum Change {
    Create(String, String),
    Update(String, String, String),
    Delete(String),
    Reorder(Vec<String>),
}

fn row(row: &Row<'_>) -> rusqlite::Result<Value> {
    Ok(
        json!({"project_key":row.get::<_,String>("project_key")?,"name":row.get::<_,String>("name")?,"instructions":row.get::<_,String>("instructions")?,"is_default":row.get::<_,bool>("is_default")?,"position":row.get::<_,i64>("position")?,"open_task_count":row.get::<_,i64>("open_task_count")?,"created_at":row.get::<_,String>("created_at")?,"updated_at":row.get::<_,String>("updated_at")?}),
    )
}

fn project(conn: &Connection, key: &str) -> rusqlite::Result<Option<Value>> {
    conn.query_row(&format!("{SELECT} WHERE p.project_key=?"), [key], row)
        .optional()
}

fn listing(conn: &Connection) -> rusqlite::Result<Value> {
    let projects = conn
        .prepare(&format!(
            "{SELECT} ORDER BY p.is_default,p.position,lower(p.name),p.project_key"
        ))?
        .query_map([], row)?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let other: i64 = conn.query_row("SELECT COUNT(*) FROM tasks WHERE project_key IS NULL AND status IN ('open','likely_done') AND suppressed=0", [], |row| row.get(0))?;
    Ok(json!({"projects":projects,"other_open_task_count":other}))
}

fn refused(code: StatusCode, message: impl Into<String>) -> ProjectError {
    ProjectError::Refused(code, message.into())
}

fn validate(conn: &Connection, name: &str, exclude: Option<&str>) -> Result<String, ProjectError> {
    let clean = name.trim();
    let code = StatusCode::UNPROCESSABLE_ENTITY;
    if clean.is_empty() {
        return Err(refused(code, "A project needs a title."));
    }
    if clean.chars().count() > 60 {
        return Err(refused(
            code,
            "A project title can be at most 60 characters.",
        ));
    }
    let folded = clean.case_fold().collect::<String>();
    if folded == "unfiled" {
        return Err(refused(
            code,
            "\"Unfiled\" is reserved for tasks that belong to no project.",
        ));
    }
    let mut statement = conn.prepare("SELECT project_key,name FROM projects ORDER BY is_default,position,lower(name),project_key")?;
    let names = statement.query_map([], |row| {
        Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))
    })?;
    for project in names {
        let (key, current) = project?;
        if Some(key.as_str()) == exclude {
            continue;
        }
        if current.trim().case_fold().collect::<String>() == folded {
            return Err(refused(
                code,
                format!("A project called \"{current}\" already exists."),
            ));
        }
    }
    Ok(clean.into())
}

fn mutable(conn: &Connection, key: &str) -> Result<Value, ProjectError> {
    let existing = project(conn, key)?
        .ok_or_else(|| refused(StatusCode::NOT_FOUND, format!("No project '{key}'.")))?;
    if existing["is_default"] == true {
        return Err(refused(
            StatusCode::CONFLICT,
            format!(
                "{} is built in and cannot be renamed, re-instructed or deleted.",
                existing["name"].as_str().unwrap()
            ),
        ));
    }
    Ok(existing)
}

fn slug(name: &str) -> String {
    let mut slug = String::new();
    let mut separator = false;
    for character in name.to_lowercase().chars() {
        if character.is_ascii_lowercase() || character.is_ascii_digit() {
            if separator && !slug.is_empty() {
                slug.push('-');
            }
            slug.push(character);
            separator = false;
        } else {
            separator = true;
        }
    }
    if slug.is_empty() {
        "project".into()
    } else {
        slug
    }
}

fn change(conn: &mut Connection, operation: Change, now: &str) -> Result<Value, ProjectError> {
    let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let result = match operation {
        Change::Create(name, instructions) => {
            let name = validate(&tx, &name, None)?;
            let base = slug(&name);
            let mut key = base.clone();
            let mut suffix = 2;
            while project(&tx, &key)?.is_some() {
                key = format!("{base}-{suffix}");
                suffix += 1;
            }
            tx.execute("INSERT INTO projects(project_key,name,instructions,is_default,created_at,updated_at,position) VALUES (?,?,?,0,?,?,(SELECT COALESCE(MAX(position),0)+1 FROM projects WHERE is_default=0))", params![key,name,instructions.trim(),now,now])?;
            project(&tx, &key)?.ok_or(rusqlite::Error::QueryReturnedNoRows)?
        }
        Change::Update(key, name, instructions) => {
            mutable(&tx, &key)?;
            let name = validate(&tx, &name, Some(&key))?;
            tx.execute(
                "UPDATE projects SET name=?,instructions=?,updated_at=? WHERE project_key=?",
                params![name, instructions.trim(), now, key],
            )?;
            project(&tx, &key)?.ok_or(rusqlite::Error::QueryReturnedNoRows)?
        }
        Change::Delete(key) => {
            mutable(&tx, &key)?;
            let affected=tx.execute("UPDATE tasks SET project_key=NULL,project_locked=0,project_basis='' WHERE project_key=?",[&key])?;
            tx.execute("DELETE FROM projects WHERE project_key=?", [&key])?;
            json!({"project_key":key,"tasks_affected":affected})
        }
        Change::Reorder(keys) => {
            if keys.iter().any(|key| key == "administrative") {
                return Err(refused(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    "Administrative always comes last and cannot be reordered.",
                ));
            }
            let expected = tx
                .prepare("SELECT project_key FROM projects WHERE is_default=0")?
                .query_map([], |row| row.get::<_, String>(0))?
                .collect::<rusqlite::Result<HashSet<_>>>()?;
            let given: HashSet<_> = keys.iter().cloned().collect();
            if keys.len() != given.len() || given != expected {
                return Err(refused(StatusCode::UNPROCESSABLE_ENTITY,"The order must list every one of your projects exactly once. Reload the list and try again."));
            }
            for (position, key) in keys.iter().enumerate() {
                tx.execute(
                    "UPDATE projects SET position=?,updated_at=? WHERE project_key=?",
                    params![(position + 1) as i64, now, key],
                )?;
            }
            listing(&tx)?
        }
    };
    tx.commit()?;
    Ok(result)
}

struct Input {
    name: String,
    instructions: String,
}

fn string_field(
    body: &Value,
    name: &str,
    default: Option<&str>,
    errors: &mut Vec<Value>,
) -> String {
    match body.get(name) {
        Some(Value::String(value)) => value.clone(),
        Some(value) => {
            errors.push(json!({"type":"string_type","loc":["body",name],"msg":"Input should be a valid string","input":value}));
            String::new()
        }
        None => match default {
            Some(value) => value.into(),
            None => {
                errors.push(json!({"type":"missing","loc":["body",name],"msg":"Field required","input":body}));
                String::new()
            }
        },
    }
}

fn project_input(body: &Value) -> Result<Input, Vec<Value>> {
    let mut errors = Vec::new();
    let name = string_field(body, "name", None, &mut errors);
    let instructions = string_field(body, "instructions", Some(""), &mut errors);
    if errors.is_empty() {
        Ok(Input { name, instructions })
    } else {
        Err(errors)
    }
}

fn order_input(body: &Value) -> Result<Vec<String>, Vec<Value>> {
    let Some(value) = body.get("project_keys") else {
        return Err(vec![
            json!({"type":"missing","loc":["body","project_keys"],"msg":"Field required","input":body}),
        ]);
    };
    let Some(values) = value.as_array() else {
        return Err(vec![
            json!({"type":"list_type","loc":["body","project_keys"],"msg":"Input should be a valid list","input":value}),
        ]);
    };
    let mut keys = Vec::new();
    let mut errors = Vec::new();
    for (index, value) in values.iter().enumerate() {
        if let Some(key) = value.as_str() {
            keys.push(key.into());
        } else {
            errors.push(json!({"type":"string_type","loc":["body","project_keys",index],"msg":"Input should be a valid string","input":value}));
        }
    }
    if errors.is_empty() {
        Ok(keys)
    } else {
        Err(errors)
    }
}

fn validation(errors: Vec<Value>) -> Response {
    (
        StatusCode::UNPROCESSABLE_ENTITY,
        Json(json!({"detail":errors})),
    )
        .into_response()
}

fn model(raw: &[u8]) -> Result<Value, Response> {
    let body = if raw.is_empty() {
        Value::Null
    } else {
        serde_json::from_slice(raw).map_err(|error| crate::task_routes::invalid_json(raw, error))?
    };
    if body.is_null() {
        Err(validation(vec![
            json!({"type":"missing","loc":["body"],"msg":"Field required","input":null}),
        ]))
    } else if !body.is_object() {
        Err(validation(vec![
            json!({"type":"model_attributes_type","loc":["body"],"msg":"Input should be a valid dictionary or object to extract fields from","input":body}),
        ]))
    } else {
        Ok(body)
    }
}

pub fn routes() -> Router<PathBuf> {
    Router::new()
        .route("/projects", get(list).post(create))
        .route("/projects/reorder", post(reorder).put(update_reorder))
        .route("/projects/{key}", put(update))
        .route("/projects/{key}/delete", post(delete))
}

async fn list(State(path): State<PathBuf>) -> Response {
    execute(path, None).await
}
async fn create(State(path): State<PathBuf>, raw: Bytes) -> Response {
    save(path, None, &raw).await
}
async fn update(State(path): State<PathBuf>, Path(key): Path<String>, raw: Bytes) -> Response {
    save(path, Some(key), &raw).await
}

async fn save(path: PathBuf, key: Option<String>, raw: &[u8]) -> Response {
    let body = match model(raw) {
        Ok(body) => body,
        Err(error) => return error,
    };
    let input = match project_input(&body) {
        Ok(input) => input,
        Err(errors) => return validation(errors),
    };
    let operation = match key {
        Some(key) => Change::Update(key, input.name, input.instructions),
        None => Change::Create(input.name, input.instructions),
    };
    execute(path, Some(operation)).await
}
// A project named Reorder has this stable key. Match the reference's PUT
// dynamic route even though POST at this path performs a reorder operation.
async fn update_reorder(State(path): State<PathBuf>, raw: Bytes) -> Response {
    save(path, Some("reorder".into()), &raw).await
}
async fn delete(State(path): State<PathBuf>, Path(key): Path<String>) -> Response {
    execute(path, Some(Change::Delete(key))).await
}
async fn reorder(State(path): State<PathBuf>, raw: Bytes) -> Response {
    let body = match model(&raw) {
        Ok(body) => body,
        Err(error) => return error,
    };
    match order_input(&body) {
        Ok(keys) => execute(path, Some(Change::Reorder(keys))).await,
        Err(errors) => validation(errors),
    }
}

async fn execute(path: PathBuf, operation: Option<Change>) -> Response {
    let result = tokio::task::spawn_blocking(move || {
        let mut conn = crate::storage::open(&path)?;
        match operation {
            Some(operation) => change(
                &mut conn,
                operation,
                &chrono::Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Micros, true),
            ),
            None => Ok(listing(&conn)?),
        }
    })
    .await;
    match result {
        Ok(Ok(value)) => Json(value).into_response(),
        Ok(Err(ProjectError::Refused(code, message))) => crate::error(code, &message),
        Ok(Err(ProjectError::Database(error))) => {
            let _ = error;
            crate::server_error()
        }
        Err(_) => crate::server_error(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn database() -> rusqlite::Connection {
        let mut conn = rusqlite::Connection::open_in_memory().unwrap();
        crate::storage::migrate(&mut conn).unwrap();
        conn
    }

    #[test]
    fn model_validation_preserves_reference_error_shapes() {
        let missing = project_input(&json!({})).err().unwrap();
        assert_eq!(
            json!(missing),
            json!([{"type":"missing","loc":["body","name"],"msg":"Field required","input":{}}])
        );
        assert_eq!(
            project_input(&json!({"name":3})).err().unwrap()[0]["type"],
            "string_type"
        );
        assert_eq!(
            project_input(&json!({"name":"Title","instructions":null}))
                .err()
                .unwrap()[0]["loc"],
            json!(["body", "instructions"])
        );
        assert_eq!(
            order_input(&json!({"project_keys":[1]})).err().unwrap()[0]["loc"],
            json!(["body", "project_keys", 0])
        );
        assert_eq!(
            order_input(&json!({"project_keys":"no"})).err().unwrap()[0]["type"],
            "list_type"
        );
    }

    #[test]
    fn project_keys_survive_rename_and_order_is_explicit() {
        let mut conn = database();
        let first = change(
            &mut conn,
            Change::Create("First project".into(), " guide ".into()),
            "now",
        )
        .unwrap();
        let second = change(&mut conn, Change::Create("Second".into(), "".into()), "now").unwrap();
        assert_eq!(first["project_key"], "first-project");
        assert_eq!(first["instructions"], "guide");
        let renamed = change(
            &mut conn,
            Change::Update("first-project".into(), "Renamed".into(), "".into()),
            "later",
        )
        .unwrap();
        assert_eq!(renamed["project_key"], "first-project");
        let reordered = change(
            &mut conn,
            Change::Reorder(vec!["second".into(), "first-project".into()]),
            "later",
        )
        .unwrap();
        assert_eq!(
            reordered["projects"][0]["project_key"],
            second["project_key"]
        );
        assert_eq!(reordered["projects"][2]["project_key"], "administrative");
    }

    #[test]
    fn protected_reserved_duplicate_and_incomplete_orders_are_rejected() {
        let mut conn = database();
        assert!(matches!(
            change(
                &mut conn,
                Change::Create("unfiled".into(), "".into()),
                "now"
            ),
            Err(ProjectError::Refused(StatusCode::UNPROCESSABLE_ENTITY, _))
        ));
        assert!(matches!(
            change(&mut conn, Change::Delete("administrative".into()), "now"),
            Err(ProjectError::Refused(StatusCode::CONFLICT, _))
        ));
        change(&mut conn, Change::Create("Straße".into(), "".into()), "now").unwrap();
        assert!(matches!(
            change(
                &mut conn,
                Change::Create("STRASSE".into(), "".into()),
                "now"
            ),
            Err(ProjectError::Refused(StatusCode::UNPROCESSABLE_ENTITY, _))
        ));
        assert!(matches!(
            change(&mut conn, Change::Reorder(vec![]), "now"),
            Err(ProjectError::Refused(StatusCode::UNPROCESSABLE_ENTITY, _))
        ));
        assert_eq!(
            listing(&conn).unwrap()["projects"]
                .as_array()
                .unwrap()
                .len(),
            2
        );
    }

    #[test]
    fn deleting_releases_task_project_lock_and_preserves_completion() {
        let mut conn = database();
        change(&mut conn, Change::Create("First".into(), "".into()), "now").unwrap();
        conn.execute("INSERT INTO tasks(task_key,cluster_key,intent,title,status,completed_at,project_key,project_locked,created_run,created_at,last_agent_run,last_refreshed_at,last_evidence_at) VALUES ('task','cluster','review','Title','done','completed','first',1,'run','now','run','now','now')", []).unwrap();
        let result = change(&mut conn, Change::Delete("first".into()), "later").unwrap();
        assert_eq!(result["tasks_affected"], 1);
        let values: (Option<String>, bool, String) = conn
            .query_row(
                "SELECT project_key,project_locked,status FROM tasks",
                [],
                |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
            )
            .unwrap();
        assert_eq!(values, (None, false, "done".into()));
    }
}
