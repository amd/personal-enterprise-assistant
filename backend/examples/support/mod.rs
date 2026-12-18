// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

use cos_backend::{
    ingest::{ingest, Cluster, Extractor, Message, SourceCollection, SourceStatus, TaskProposal},
    storage,
};
use serde::Deserialize;
use std::{error::Error, io, path::Path};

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

pub fn replay(database: &Path, reader: impl io::Read) -> Result<(), Box<dyn Error>> {
    let input: Snapshot = serde_json::from_reader(reader)?;
    let mut db = storage::open(database)?;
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
