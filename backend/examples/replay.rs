// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//! Replay a normalized connector snapshot and scripted extraction in a fresh process.

use clap::Parser;
mod support;
use std::{error::Error, io, path::PathBuf};
#[derive(Parser)]
struct Args {
    database: PathBuf,
}

fn main() -> Result<(), Box<dyn Error>> {
    support::replay(&Args::parse().database, io::stdin().lock())
}
