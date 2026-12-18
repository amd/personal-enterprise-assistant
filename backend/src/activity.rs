// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

use crate::{integer, integer_error, server_error, storage, tasks};
use axum::{
    extract::{Query, State},
    http::StatusCode,
    response::{IntoResponse, Response},
    Json,
};
use rusqlite::{Connection, Result};
use serde_json::{json, Value};
use std::{collections::HashMap, path::PathBuf};

pub(crate) async fn recent(
    State(path): State<PathBuf>,
    Query(query): Query<HashMap<String, String>>,
) -> Response {
    let limit = match query.get("limit") {
        None => 50,
        Some(raw) => match integer(raw) {
            Some(n) => n.clamp(1, 200),
            None => {
                return (
                    StatusCode::UNPROCESSABLE_ENTITY,
                    Json(json!({"detail":[integer_error("limit",raw)]})),
                )
                    .into_response()
            }
        },
    };
    match tokio::task::spawn_blocking(move || read(&storage::open(&path)?, limit)).await {
        Ok(Ok(rows)) => Json(rows).into_response(),
        _ => server_error(),
    }
}

fn timestamp(raw: &str) -> Result<String> {
    tasks::parse_date(raw)
        .map(tasks::isoformat)
        .ok_or(rusqlite::Error::InvalidQuery)
}

fn read(db: &Connection, limit: i64) -> Result<Vec<Value>> {
    // Chat turns share this table but appear in their own session history.
    let mut runs = db.prepare(
        "SELECT run_id,MIN(started_at),SUM(duration_ms) FROM run_stages
        WHERE run_id <> '' GROUP BY run_id ORDER BY MIN(started_at) DESC LIMIT ?",
    )?;
    let mut stages = db.prepare(
        "SELECT stage,seq,started_at,duration_ms,items_in,items_out,tag,model,placement,
                calls,input_tokens,cached_input_tokens,output_tokens,default_used,outcome,error,detail_json AS detail
         FROM run_stages WHERE run_id=? ORDER BY seq",
    )?;
    let rows = runs.query_map([limit], |row| {
        let id: String = row.get(0)?;
        let details = stages
            .query_map([&id], stage)?
            .collect::<Result<Vec<_>>>()?;
        Ok(json!({
            "kind": "sync", "thread_id": "", "id": id,
            "started_at": timestamp(&row.get::<_, String>(1)?)?,
            "duration_ms": row.get::<_, i64>(2)?, "stages": details
        }))
    })?;
    rows.collect()
}

fn stage(row: &rusqlite::Row<'_>) -> Result<Value> {
    let mut data = storage::object(row)?;
    data["started_at"] = timestamp(row.get_ref("started_at")?.as_str()?)?.into();
    data["default_used"] = row.get::<_, bool>("default_used")?.into();
    data["detail"] = serde_json::from_str::<Value>(row.get_ref("detail")?.as_str()?)
        .ok()
        .filter(Value::is_object)
        .unwrap_or_else(|| json!({}));
    Ok(data)
}
