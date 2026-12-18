// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

use std::{collections::BTreeMap, env, fs, path::PathBuf};

fn main() {
    let directory = "../src/chief_of_staff/storage/migrations";
    println!("cargo:rerun-if-changed={directory}");
    let mut migrations = BTreeMap::new();
    for entry in fs::read_dir(directory).unwrap() {
        let path = entry.unwrap().path();
        if path.extension().is_none_or(|ext| ext != "sql") {
            continue;
        }
        let stem = path.file_stem().unwrap().to_str().unwrap();
        let (version, name) = stem.split_once('_').expect("numbered migration");
        let version: i64 = version.parse().expect("numeric migration version");
        let sql = fs::read_to_string(&path).unwrap();
        assert!(
            migrations.insert(version, (name.to_owned(), sql)).is_none(),
            "duplicate migration {version}"
        );
    }
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap()).join("migrations.rs");
    let entries: Vec<_> = migrations
        .into_iter()
        .map(|(v, (name, sql))| (v, name, sql))
        .collect();
    fs::write(out, format!("&{entries:?}")).unwrap();
}
