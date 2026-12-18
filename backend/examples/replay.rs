// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//! Replay a normalized connector snapshot and scripted extraction in a fresh process.

use clap::Parser;
use cos_backend::{
    ingest::{ingest, Cluster, Extractor, Message, SourceCollection, SourceStatus, TaskProposal},
    storage,
};
use serde::Deserialize;
use std::{error::Error, io, path::PathBuf};

#[derive(Parser)]
struct Args {
    database: PathBuf,
}

#[derive(Deserialize)]
struct Snapshot {
    source: String,
    messages: Vec<Message>,
    run_id: String,
    now: String,
    proposal: TaskProposal,
}

struct Scripted(TaskProposal);

impl Extractor for Scripted {
    fn extract(&self, _: &Cluster) -> Result<Vec<TaskProposal>, String> {
        Ok(vec![self.0.clone()])
    }
}

fn main() -> Result<(), Box<dyn Error>> {
    let args = Args::parse();
    let input: Snapshot = serde_json::from_reader(io::stdin().lock())?;
    let mut db = storage::open(&args.database)?;
    storage::migrate(&mut db)?;
    let source = SourceCollection::Ready {
        source: input.source,
        messages: input.messages,
    };
    let report = ingest(
        &mut db,
        [source],
        &Scripted(input.proposal),
        &input.run_id,
        &input.now,
    )?;
    if report.outcomes[0].status != SourceStatus::Succeeded {
        return Err("fixture ingestion failed".into());
    }
    Ok(())
}
