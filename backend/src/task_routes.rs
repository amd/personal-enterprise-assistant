// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

use crate::tasks::{self, Action, TaskError};
use crate::{error, server_error};
use axum::{
    body::Bytes,
    extract::{Path, State},
    http::StatusCode,
    response::{IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use serde_json::{json, Value};
use std::path::PathBuf;

pub fn routes() -> Router<PathBuf> {
    Router::new()
        .route("/tasks/{task_key}", get(detail))
        .route("/tasks/{task_key}/edit", post(edit))
        .route("/tasks/{task_key}/status", post(status))
        .route("/tasks/{task_key}/unlock", post(unlock))
}

async fn detail(State(database): State<PathBuf>, Path(key): Path<String>) -> Response {
    match tokio::task::spawn_blocking(move || {
        let conn = crate::storage::open(&database)?;
        tasks::detail(&conn, &key)
    })
    .await
    {
        Ok(Ok(Some(value))) => Json(value).into_response(),
        Ok(Ok(None)) => error(StatusCode::NOT_FOUND, "No such task."),
        _ => server_error(),
    }
}

async fn edit(State(db): State<PathBuf>, Path(key): Path<String>, body: Bytes) -> Response {
    update(db, key, &body, "field", true, Action::Edit).await
}

async fn status(State(db): State<PathBuf>, Path(key): Path<String>, body: Bytes) -> Response {
    update(db, key, &body, "status", false, |value, _| {
        Action::Status(value)
    })
    .await
}

async fn unlock(State(db): State<PathBuf>, Path(key): Path<String>, body: Bytes) -> Response {
    update(db, key, &body, "field", false, |value, _| {
        Action::Unlock(value)
    })
    .await
}

async fn update(
    database: PathBuf,
    key: String,
    raw: &[u8],
    field: &str,
    needs_value: bool,
    action: fn(String, Value) -> Action,
) -> Response {
    let mut body = if raw.is_empty() {
        Value::Null
    } else {
        match serde_json::from_slice(raw) {
            Ok(body) => body,
            Err(err) => return invalid_json(raw, err),
        }
    };
    let mut errors = Vec::new();
    let missing = |name: &str| json!({"type":"missing","loc":["body",name],"msg":"Field required","input":null});
    match body.get(field) {
        None => errors.push(missing(field)),
        Some(value) if !value.is_string() => errors.push(json!({"type":"string_type",
            "loc":["body",field],"msg":"Input should be a valid string","input":value})),
        _ => {}
    }
    if needs_value && body.get("value").is_none() {
        errors.push(missing("value"));
    }
    if !errors.is_empty() {
        return (
            StatusCode::UNPROCESSABLE_ENTITY,
            Json(json!({"detail": errors})),
        )
            .into_response();
    }
    let value = body[field].as_str().unwrap().to_owned();
    let action = action(value, body["value"].take());
    let result = tokio::task::spawn_blocking(move || {
        let mut conn = crate::storage::open(&database)?;
        let now = chrono::Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Micros, true);
        tasks::mutate(&mut conn, &key, action, &now)
    })
    .await;
    match result {
        Ok(Ok(Some(task))) => Json(json!({"task": task})).into_response(),
        Ok(Ok(None)) => error(StatusCode::NOT_FOUND, "No such task."),
        Ok(Err(TaskError::Invalid(message))) => error(StatusCode::UNPROCESSABLE_ENTITY, &message),
        _ => server_error(),
    }
}

pub(crate) fn invalid_json(raw: &[u8], err: serde_json::Error) -> Response {
    let text = String::from_utf8_lossy(raw);
    let offset = if err.is_eof() {
        text.chars().count()
    } else {
        text.split_inclusive('\n')
            .take(err.line().saturating_sub(1))
            .map(|line| line.chars().count())
            .sum::<usize>()
            + err.column().saturating_sub(1)
    };
    let reason = match text[..text
        .char_indices()
        .nth(offset)
        .map_or(text.len(), |(i, _)| i)]
        .trim_end()
        .chars()
        .next_back()
    {
        Some('{') => "Expecting property name enclosed in double quotes",
        _ => "Expecting value",
    };
    (
        StatusCode::UNPROCESSABLE_ENTITY,
        Json(json!({"detail":[{
            "type":"json_invalid","loc":["body",offset],"msg":"JSON decode error",
            "input":{},"ctx":{"error":reason}
        }]})),
    )
        .into_response()
}
