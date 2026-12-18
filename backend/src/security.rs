// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

use crate::error;
use axum::{
    extract::{Request, State},
    http::{header::*, HeaderMap, Method, StatusCode},
    middleware::Next,
    response::{IntoResponse, Response},
};
use std::sync::Arc;
use subtle::ConstantTimeEq;

const METHODS: &str = "GET, POST, PUT, DELETE";
const HEADERS: &str = "Accept, Accept-Language, Authorization, Content-Language, Content-Type";

#[derive(Clone)]
pub(super) struct Policy {
    origins: Arc<[String]>,
    token: Arc<str>,
}

impl Policy {
    pub(super) fn new(port: u16, token: String) -> Self {
        let dev = std::env::var("COS_DEV_VITE_PORT")
            .ok()
            .and_then(|value| value.parse::<u16>().ok())
            .unwrap_or(1420);
        Self {
            origins: Arc::new([
                "tauri://localhost".into(),
                "https://tauri.localhost".into(),
                "http://tauri.localhost".into(),
                format!("http://127.0.0.1:{port}"),
                format!("http://localhost:{port}"),
                format!("http://127.0.0.1:{dev}"),
                format!("http://localhost:{dev}"),
            ]),
            token: token.into(),
        }
    }

    fn reject(&self, req: &Request, allowed: bool) -> Option<Response> {
        let headers = req.headers();
        let host = text(headers, HOST).trim().to_ascii_lowercase();
        let name = match host.rsplit_once(':') {
            Some((name, _)) if !name.contains(':') || name == "[::1]" => name,
            _ => &host,
        };
        if !matches!(name, "127.0.0.1" | "localhost" | "[::1]" | "::1") {
            return Some(error(StatusCode::FORBIDDEN, "Not served to that host."));
        }
        if headers.contains_key(ORIGIN) && !allowed {
            return Some(error(StatusCode::FORBIDDEN, "Cross-site request refused."));
        }
        if req.uri().path() == "/health" {
            return None;
        }
        if self.token.is_empty() {
            return Some(error(
                StatusCode::SERVICE_UNAVAILABLE,
                "The API has no token configured. Restart with `cos serve`.",
            ));
        }
        let valid = text(headers, AUTHORIZATION)
            .split_once(' ')
            .is_some_and(|(scheme, value)| {
                scheme.eq_ignore_ascii_case("bearer")
                    && bool::from(value.as_bytes().ct_eq(self.token.as_bytes()))
            });
        (!valid).then(|| error(StatusCode::UNAUTHORIZED, "Invalid or missing token."))
    }
}

fn text(headers: &HeaderMap, name: HeaderName) -> &str {
    headers
        .get(name)
        .and_then(|v| v.to_str().ok())
        .unwrap_or_default()
}

fn preflight(headers: &HeaderMap, allowed: bool) -> Response {
    let mut failures = Vec::new();
    if !allowed {
        failures.push("origin");
    }
    if !METHODS
        .split(", ")
        .any(|m| m == text(headers, ACCESS_CONTROL_REQUEST_METHOD))
    {
        failures.push("method");
    }
    if headers.contains_key(ACCESS_CONTROL_REQUEST_HEADERS)
        && text(headers, ACCESS_CONTROL_REQUEST_HEADERS)
            .split(',')
            .any(|key| {
                !HEADERS
                    .split(", ")
                    .any(|h| h.eq_ignore_ascii_case(key.trim()))
            })
    {
        failures.push("headers");
    }
    if headers.contains_key("access-control-request-private-network") {
        failures.push("private-network");
    }
    let mut response = if failures.is_empty() {
        "OK".into_response()
    } else {
        (
            StatusCode::BAD_REQUEST,
            format!("Disallowed CORS {}", failures.join(", ")),
        )
            .into_response()
    };
    let headers = response.headers_mut();
    headers.insert(
        ACCESS_CONTROL_ALLOW_METHODS,
        HeaderValue::from_static(METHODS),
    );
    headers.insert(
        ACCESS_CONTROL_ALLOW_HEADERS,
        HeaderValue::from_static(HEADERS),
    );
    headers.insert(ACCESS_CONTROL_MAX_AGE, HeaderValue::from_static("600"));
    headers.insert(VARY, HeaderValue::from_static(
        "Origin, Access-Control-Request-Method, Access-Control-Request-Headers, Access-Control-Request-Private-Network"));
    response
}

pub(super) async fn local_only(State(policy): State<Policy>, req: Request, next: Next) -> Response {
    let origin = req.headers().get(ORIGIN).cloned();
    let allowed = origin
        .as_ref()
        .is_some_and(|value| policy.origins.iter().any(|o| value == o.as_str()));
    let is_preflight = req.method() == Method::OPTIONS
        && origin.is_some()
        && req.headers().contains_key(ACCESS_CONTROL_REQUEST_METHOD);
    let mut response = if is_preflight {
        preflight(req.headers(), allowed)
    } else if let Some(rejection) = policy.reject(&req, allowed) {
        rejection
    } else {
        next.run(req).await
    };
    if let Some(value) = origin.filter(|_| allowed) {
        response
            .headers_mut()
            .insert(ACCESS_CONTROL_ALLOW_ORIGIN, value);
    }
    if !is_preflight {
        response
            .headers_mut()
            .append(VARY, HeaderValue::from_static("Origin"));
    }
    response
}
