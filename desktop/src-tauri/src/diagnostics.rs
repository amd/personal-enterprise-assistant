// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//! Metadata-only startup capture, available even when Python or React cannot start.

use serde::Deserialize;
use serde_json::json;
use std::fs::{self, File, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};
use std::time::{SystemTime, UNIX_EPOCH};

const MAX_BYTES: u64 = 2 * 1024 * 1024;
const MAX_RAW_BYTES: u64 = 100 * 1024 * 1024;
const LIMIT_NOTICE: &[u8] =
    b"\nDiagnostic log reached its 100 MiB limit; further trace data is omitted.\n";
static LOG: OnceLock<Mutex<PathBuf>> = OnceLock::new();

pub(crate) fn data_dir() -> Option<PathBuf> {
    std::env::var_os("COS_DATA_DIR")
        .map(PathBuf::from)
        .or_else(|| local_app_data().map(|p| p.join("ChiefOfStaff")))
}

/// Matches `platforms.local_app_data` in Python: both sides must name one directory.
fn local_app_data() -> Option<PathBuf> {
    if let Some(path) = std::env::var_os("LOCALAPPDATA") {
        return Some(PathBuf::from(path));
    }
    if cfg!(target_os = "macos") {
        return std::env::var_os("HOME").map(|home| PathBuf::from(home).join(".local/share"));
    }
    None
}

/// `COS_VERBOSE` levels (0 off, 1-3 on) are parsed the same way as Python's
/// `diagnostics.level`. Native events are few, so any level above 0 records all of them.
fn level_of(text: &str, default: u8) -> u8 {
    match text.trim().to_ascii_lowercase().as_str() {
        "0" | "false" | "no" | "off" => 0,
        "true" | "yes" | "on" => 1,
        t if !t.is_empty() && t.bytes().all(|b| b.is_ascii_digit()) => t.parse::<u8>().unwrap_or(3).min(3),
        _ => default,
    }
}

pub fn enabled() -> bool {
    let level = match std::env::var("COS_VERBOSE") {
        Ok(value) => level_of(&value, 0),
        Err(_) => data_dir()
            .and_then(|p| fs::read(p.join("diagnostics.enabled")).ok())
            .map(|bytes| level_of(&String::from_utf8_lossy(&bytes), 2))
            .unwrap_or(0),
    };
    level > 0
}

fn append_raw(dir: &Path, line: &[u8]) -> std::io::Result<()> {
    let lock = OpenOptions::new()
        .create(true)
        .truncate(false)
        .read(true)
        .write(true)
        .open(dir.join("diagnostics.lock"))?;
    lock.lock()?;
    if lock.metadata()?.len() > 0 {
        return Ok(());
    }
    let mut file = OpenOptions::new()
        .create(true)
        .append(true)
        .open(dir.join("ChiefOfStaff-diagnostics.log"))?;
    let available = MAX_RAW_BYTES.saturating_sub(file.metadata()?.len());
    if available > LIMIT_NOTICE.len() as u64 {
        if line.len() as u64 + 1 + LIMIT_NOTICE.len() as u64 <= available {
            file.write_all(line)?;
            file.write_all(b"\n")?;
        } else {
            file.write_all(LIMIT_NOTICE)?;
            lock.set_len(1)?;
        }
    }
    Ok(())
}

fn append(path: &Path, line: &[u8]) -> std::io::Result<()> {
    if path.metadata().map(|m| m.len()).unwrap_or(0) >= MAX_BYTES {
        let backup = path.with_extension("log.1");
        if backup.exists() {
            fs::remove_file(&backup)?;
        }
        fs::rename(path, backup)?;
    }
    let mut file = OpenOptions::new().create(true).append(true).open(path)?;
    file.write_all(line)?;
    file.write_all(b"\n")
}

pub fn record(event: &str, detail: serde_json::Value) {
    let Some(log) = LOG.get() else { return };
    let Ok(path) = log.lock() else { return };
    let line = json!({
        "epoch_ms": SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_millis(),
        "pid": std::process::id(), "event": event, "detail": detail
    });
    if let Err(error) = append(&path, line.to_string().as_bytes()) {
        eprintln!("desktop diagnostics write failed: {:?}", error.kind());
    }
    if let Some(dir) = path.parent() {
        if let Err(error) = append_raw(dir, line.to_string().as_bytes()) {
            eprintln!("shared diagnostics write failed: {:?}", error.kind());
        }
    }
}

pub fn init() {
    if !enabled() {
        return;
    }
    let root = data_dir();
    let Some(root) = root else {
        eprintln!("desktop diagnostics unavailable: no data directory");
        return;
    };
    let dir = root.join("logs");
    let setup = || -> std::io::Result<PathBuf> {
        fs::create_dir_all(&dir)?;
        let mut old: Vec<_> = fs::read_dir(&dir)?
            .filter_map(Result::ok)
            .filter(|e| {
                let name = e.file_name().to_string_lossy().into_owned();
                name.strip_prefix("desktop-")
                    .and_then(|n| n.strip_suffix(".log").or_else(|| n.strip_suffix(".log.1")))
                    .is_some_and(|pid| !pid.is_empty() && pid.chars().all(|c| c.is_ascii_digit()))
            })
            .collect();
        old.sort_by_key(|e| std::cmp::Reverse(e.metadata().and_then(|m| m.modified()).ok()));
        for entry in old.into_iter().skip(18) {
            if let Err(error) = fs::remove_file(entry.path()) {
                eprintln!("desktop diagnostic retention skipped: {:?}", error.kind());
            }
        }
        let path = dir.join(format!("desktop-{}.log", std::process::id()));
        File::options().create(true).append(true).open(&path)?;
        Ok(path)
    };
    match setup() {
        Ok(path) => {
            let _ = LOG.set(Mutex::new(path));
        }
        Err(error) => {
            eprintln!("desktop diagnostics unavailable: {:?}", error.kind());
            return;
        }
    }
    let previous = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        record(
            "native.panic",
            json!({
                "file": info.location().and_then(|p| Path::new(p.file()).file_name()).and_then(|p| p.to_str()),
                "line": info.location().map(|p| p.line())
            }),
        );
        previous(info);
    }));
    record(
        "desktop.start",
        json!({ "version": env!("CARGO_PKG_VERSION") }),
    );
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum FrontendEvent {
    ScriptReady,
    DomReady,
    WindowLoaded,
    JavascriptError,
    ResourceError,
    UnhandledRejection,
    ReactCaught,
    ReactUncaught,
    ReactRecoverable,
    ReactMounted,
}

#[tauri::command]
pub fn frontend_diagnostic(event: FrontendEvent, line: Option<u32>, column: Option<u32>) {
    record(
        "frontend",
        json!({ "kind": format!("{event:?}"), "line": line, "column": column }),
    );
}

// A plugin script runs after Tauri's IPC core but before application modules.
pub const INIT_SCRIPT: &str = include_str!("diagnostics.js");

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn verbose_levels_parse_like_python() {
        for (text, default, want) in [
            ("0", 2, 0), ("off", 2, 0), ("1", 0, 1), ("true", 0, 1),
            ("2", 0, 2), (" 3\n", 0, 3), ("9", 0, 3), ("junk", 0, 0),
            ("diagnostic-preview", 2, 2), ("", 2, 2),
        ] {
            assert_eq!(level_of(text, default), want, "{text:?}");
        }
    }

    #[test]
    fn rotates_and_rejects_arbitrary_frontend_payloads() {
        let dir = std::env::temp_dir().join(format!("cos-diagnostics-test-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let path = dir.join("desktop.log");
        let file = File::create(&path).unwrap();
        file.set_len(MAX_BYTES).unwrap();
        drop(file);
        append(&path, b"next").unwrap();
        assert_eq!(fs::read_to_string(&path).unwrap(), "next\n");
        assert_eq!(
            path.with_extension("log.1").metadata().unwrap().len(),
            MAX_BYTES
        );
        assert!(serde_json::from_str::<FrontendEvent>("\"secret text\"").is_err());
        append_raw(&dir, b"native startup").unwrap();
        assert_eq!(
            fs::read_to_string(dir.join("ChiefOfStaff-diagnostics.log")).unwrap(),
            "native startup\n"
        );
        fs::remove_file(dir.join("ChiefOfStaff-diagnostics.log")).unwrap();
        fs::remove_file(dir.join("diagnostics.lock")).unwrap();
        fs::remove_file(path.with_extension("log.1")).unwrap();
        fs::remove_file(path).unwrap();
        fs::remove_dir(dir).unwrap();
    }
}
