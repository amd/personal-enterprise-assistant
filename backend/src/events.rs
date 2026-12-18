// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

use axum::{
    response::{sse::Event, IntoResponse, Sse},
    Extension,
};
use chrono::{SecondsFormat, Utc};
use serde_json::Value;
use std::{convert::Infallible, time::Duration};
use tokio::sync::broadcast::{self, error::RecvError};

#[derive(Clone)]
pub struct Events(broadcast::Sender<(&'static str, String)>);

impl Default for Events {
    fn default() -> Self {
        Self(broadcast::channel(256).0)
    }
}

impl Events {
    pub fn emit(&self, kind: &'static str, mut fields: Value) {
        if self.0.receiver_count() == 0 {
            return;
        }
        fields["at"] = Utc::now()
            .to_rfc3339_opts(SecondsFormat::Micros, true)
            .into();
        let _ = self.0.send((kind, fields.to_string()));
    }
}

pub(crate) async fn stream(Extension(events): Extension<Events>) -> impl IntoResponse {
    let mut inbox = events.0.subscribe();
    let stream = async_stream::stream! {
        loop {
            let frame = match tokio::time::timeout(Duration::from_secs(15), inbox.recv()).await {
                Ok(Ok((name, data))) => Event::default().event(name).data(data),
                Err(_) => Event::default().event("ping").data("{}"),
                // Reconnect when a slow client has fallen behind the bounded queue.
                Ok(Err(RecvError::Closed | RecvError::Lagged(_))) => break,
            };
            yield Ok::<_, Infallible>(frame);
        }
    };
    Sse::new(stream)
}
