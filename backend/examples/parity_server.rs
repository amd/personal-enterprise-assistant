// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//! Test entry point. Keep the synthetic token outside installed launchers.

use clap::Parser;
use std::{net::Ipv4Addr, path::PathBuf};
use tokio::net::TcpListener;

#[derive(Parser)]
struct Args {
    #[arg(long)]
    database: PathBuf,
    #[arg(long, default_value_t = 0)]
    port: u16,
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args = Args::parse();
    let token = std::env::var("COS_PARITY_TOKEN")?;
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, args.port)).await?;
    let address = listener.local_addr()?;
    let app = cos_backend::router(args.database, address.port(), token);
    println!("http://{address}");
    axum::serve(listener, app).await?;
    Ok(())
}
