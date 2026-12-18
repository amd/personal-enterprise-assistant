// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//! Manual sync orchestration.
//!
//! A production collector is injected by the application composition root.
//! This module never substitutes a fixture collector when one is unavailable.

use axum::{
    extract::{Query, State},
    http::StatusCode,
    response::{IntoResponse, Response},
    routing::post,
    Extension, Json, Router,
};
use serde::Deserialize;
use serde_json::json;
use std::{
    panic::{catch_unwind, AssertUnwindSafe},
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
    time::Instant,
};

pub const NO_SOURCES_MESSAGE: &str = "No connected sync sources. Open Settings > Onboarding to configure or reconnect a source, then sync again.";

pub type Collector = dyn Fn(&Path, i64, bool) -> Result<(), String> + Send + Sync + 'static;

#[derive(Clone)]
pub struct Runtime {
    inner: Arc<Inner>,
}

struct Inner {
    collector: Option<Arc<Collector>>,
    running: AtomicBool,
}

impl Runtime {
    pub fn new(collector: Option<Arc<Collector>>) -> Self {
        Self {
            inner: Arc::new(Inner {
                collector,
                running: AtomicBool::new(false),
            }),
        }
    }

    pub fn is_running(&self) -> bool {
        self.inner.running.load(Ordering::Acquire)
    }

    pub fn has_collector(&self) -> bool {
        self.inner.collector.is_some()
    }

    fn collector(&self) -> Option<Arc<Collector>> {
        self.inner.collector.clone()
    }

    fn begin(&self) -> Option<RunningGuard> {
        self.inner
            .running
            .compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
            .ok()
            .map(|_| RunningGuard(self.clone()))
    }
}

struct RunningGuard(Runtime);

impl Drop for RunningGuard {
    fn drop(&mut self) {
        self.0.inner.running.store(false, Ordering::Release);
    }
}

#[derive(Deserialize)]
struct SyncQuery {
    #[serde(default)]
    hours: i64,
    #[serde(default = "default_extract")]
    extract: bool,
}

const fn default_extract() -> bool {
    true
}

pub fn routes() -> Router<PathBuf> {
    Router::new().route("/sync", post(trigger))
}

async fn trigger(
    Extension(runtime): Extension<Runtime>,
    Extension(events): Extension<crate::events::Events>,
    State(database): State<PathBuf>,
    Query(query): Query<SyncQuery>,
) -> Response {
    let Some(collector) = runtime.collector() else {
        return (
            StatusCode::CONFLICT,
            Json(json!({"detail": NO_SOURCES_MESSAGE})),
        )
            .into_response();
    };
    let Some(guard) = runtime.begin() else {
        events.emit(
            "sync.skipped",
            json!({"trigger": "manual", "reason": "already_running"}),
        );
        return started();
    };

    let marker_path = database.clone();
    let marked = tokio::task::spawn_blocking(move || {
        let connection = crate::storage::open(&marker_path)?;
        crate::status::mark_first_sync_started(&connection)
    })
    .await;
    if !matches!(marked, Ok(Ok(()))) {
        return crate::server_error();
    }

    events.emit(
        "sync.started",
        json!({"trigger": "manual", "window_hours": query.hours}),
    );
    tokio::task::spawn_blocking(move || {
        let started = Instant::now();
        let outcome = catch_unwind(AssertUnwindSafe(|| {
            collector(&database, query.hours, query.extract)
        }));
        let mut payload = json!({"trigger":"manual", "duration_ms":started.elapsed().as_millis()});
        match outcome {
            Ok(Ok(())) => payload["outcome"] = "ok".into(),
            failure => {
                payload["outcome"] = "failed".into();
                payload["reason"] = if failure.is_err() {
                    "collector_panicked"
                } else {
                    "collector_failed"
                }
                .into();
            }
        }
        drop(guard);
        events.emit("sync.finished", payload);
    });
    started()
}

fn started() -> Response {
    Json(json!({"started": true, "detail": "Watch /events for progress."})).into_response()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{path::Path, sync::Arc};

    #[test]
    fn runtime_is_single_flight_and_releases_when_the_guard_drops() {
        let runtime = Runtime::new(Some(Arc::new(|_: &Path, _, _| Ok(()))));
        assert!(!runtime.is_running());
        let guard = runtime.begin().expect("first run acquires the guard");
        assert!(runtime.is_running());
        assert!(runtime.begin().is_none());
        drop(guard);
        assert!(!runtime.is_running());
    }

    #[test]
    fn an_absent_collector_is_distinguished_from_a_running_collector() {
        let unavailable = Runtime::new(None);
        assert!(!unavailable.has_collector());
        assert!(!unavailable.is_running());

        let available = Runtime::new(Some(Arc::new(|_: &Path, _, _| Ok(()))));
        assert!(available.has_collector());
        assert!(!available.is_running());
    }
}
