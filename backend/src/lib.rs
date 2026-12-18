// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

use axum::{
    extract::{Query, State},
    http::StatusCode,
    middleware,
    response::{IntoResponse, Response},
    routing::get,
    Json, Router,
};
use rusqlite::{Connection, OpenFlags};
use serde_json::{json, Value};
use std::{collections::HashMap, path::PathBuf};

mod activity;
pub mod events;
pub mod ingest;
mod projects;
mod security;
pub mod status;
pub mod storage;
pub mod sync;
mod task_routes;
pub mod tasks;

pub fn router(
    database: PathBuf,
    port: u16,
    token: String,
    config: status::StatusConfig,
    runtime: sync::Runtime,
) -> Router {
    Router::new()
        .route("/activity", get(activity::recent))
        .route("/health", get(health))
        .route("/tasks", get(list_tasks))
        .merge(task_routes::routes())
        .merge(projects::routes())
        .merge(status::routes())
        .merge(sync::routes())
        .route("/events", get(events::stream))
        .layer(axum::Extension(events::Events::default()))
        .layer(axum::Extension(config))
        .layer(axum::Extension(runtime))
        .layer(middleware::from_fn_with_state(
            security::Policy::new(port, token),
            security::local_only,
        ))
        .with_state(database)
}

async fn health() -> Json<serde_json::Value> {
    Json(json!({"status": "ok", "version": env!("CARGO_PKG_VERSION")}))
}

fn integer(raw: &str) -> Option<i64> {
    let text = raw.trim();
    let number = match text.split_once('.') {
        Some((whole, fraction)) if !fraction.is_empty() && fraction.bytes().all(|b| b == b'0') => {
            whole
        }
        _ => text,
    };
    number.parse().ok()
}

async fn list_tasks(
    State(database): State<PathBuf>,
    Query(mut query): Query<HashMap<String, String>>,
) -> Response {
    let mut errors = Vec::<Value>::new();
    let mut parse = |key: &str| {
        let raw = query.get(key)?;
        let value = integer(raw);
        if value.is_none() {
            errors.push(integer_error(key, raw));
        } else if key == "max_age_days" && value.is_some_and(|v| v <= 0) {
            errors.push(json!({"type":"greater_than","loc":["query",key],
                "msg":"Input should be greater than 0","input":raw,"ctx":{"gt":0}}));
        }
        value
    };
    let limit = parse("limit").unwrap_or(50);
    let age = parse("max_age_days");
    if !errors.is_empty() {
        return (
            StatusCode::UNPROCESSABLE_ENTITY,
            Json(json!({"detail": errors})),
        )
            .into_response();
    }
    let status = query
        .remove("status_filter")
        .unwrap_or_else(|| "open".into());
    if !matches!(status.as_str(), "open" | "done" | "dismissed") {
        return error(
            StatusCode::UNPROCESSABLE_ENTITY,
            "status must be one of ['dismissed', 'done', 'open']",
        );
    }
    let result = tokio::task::spawn_blocking(move || {
        let db = Connection::open_with_flags(database, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
        tasks::list(&db, &status, limit, age, chrono::Utc::now())
    })
    .await;
    match result {
        Ok(Ok(rows)) => Json(rows).into_response(),
        _ => server_error(),
    }
}

fn server_error() -> Response {
    (
        StatusCode::INTERNAL_SERVER_ERROR,
        Json(json!({"detail": {
            "reason":"server_error",
            "message":"The Chief of Staff service hit an unexpected error.",
            "remedy":"Check the service log for the traceback."
        }})),
    )
        .into_response()
}

fn error(code: StatusCode, detail: &str) -> Response {
    (code, Json(json!({"detail": detail}))).into_response()
}

fn integer_error(key: &str, raw: &str) -> Value {
    json!({"type":"int_parsing","loc":["query",key],
                "msg":"Input should be a valid integer, unable to parse string as an integer","input":raw})
}
