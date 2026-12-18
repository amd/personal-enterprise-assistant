// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//! Test entry point. Keep the synthetic token outside installed launchers.

mod support;
use clap::Parser;
use cos_backend::{status::StatusConfig, storage, sync::Runtime};
use std::{net::Ipv4Addr, path::PathBuf};
use tokio::net::TcpListener;

#[derive(Parser)]
struct Args {
    #[arg(long)]
    database: PathBuf,
    #[arg(long, default_value_t = 0)]
    port: u16,
    #[arg(long)]
    snapshot: Option<PathBuf>,
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args = Args::parse();
    let token = std::env::var("COS_PARITY_TOKEN")?;
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, args.port)).await?;
    let address = listener.local_addr()?;
    storage::migrate(&mut storage::open(&args.database)?)?;
    let runtime = match args.snapshot {
        None => Runtime::new(None),
        Some(snapshot) => Runtime::new(Some(std::sync::Arc::new(move |path, _, _| {
            let file = std::fs::File::open(&snapshot).map_err(|e| e.to_string())?;
            support::replay(path, file).map_err(|e| e.to_string())
        }))),
    };
    let config = StatusConfig {
        timezone: chrono_tz::UTC,
        briefing_hour: 7,
        embedding_model: "nomic-embed-text-v1-GGUF".into(),
        index_batch_limit: 500,
        index_on_sync: true,
    };
    let app = cos_backend::router(args.database, address.port(), token, config, runtime);
    println!("http://{address}");
    axum::serve(listener, app).await?;
    Ok(())
}
