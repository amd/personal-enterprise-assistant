// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//! What the Windows installer does to a running service, done at launch on macOS.
//!
//! Replacing the app in Applications leaves the previous copy's service
//! running, out of files that no longer exist. The new app stops it and lets
//! the normal startup path start its own.

use std::io::{Read, Write};
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

const REPLY_TIMEOUT: Duration = Duration::from_secs(3);
const STOP_TIMEOUT: Duration = Duration::from_secs(30);

/// Written by `cos service install` and by the service's own first launch.
pub fn login_agent_registered() -> bool {
    std::env::var_os("HOME").is_some_and(|home| {
        PathBuf::from(home)
            .join("Library/LaunchAgents/com.amd.chiefofstaff.service.plist")
            .is_file()
    })
}

/// Stop a service of another version, or one started before this copy of the same
/// version was installed. True once the port is free again.
pub fn stop_outdated(port: u16) -> bool {
    let bundled = std::env::current_exe()
        .ok()
        .and_then(|executable| super::colocated_backend(&executable));
    let (Some(binary), Some(running)) = (bundled, running_version(port)) else {
        return false;
    };
    if running == env!("CARGO_PKG_VERSION") && !predates_install(&binary) {
        return false;
    }
    super::diagnostics::record(
        "backend.outdated",
        serde_json::json!({ "running": running, "app": env!("CARGO_PKG_VERSION") }),
    );
    // Authenticated with this user's own token, so nothing else can be stopped.
    let _ = Command::new(binary)
        .args(["internal", "shutdown-backend"])
        .env("COS_API_PORT", port.to_string())
        .output();
    let deadline = Instant::now() + STOP_TIMEOUT;
    while super::is_backend_listening(port) {
        if Instant::now() >= deadline {
            return false;
        }
        std::thread::sleep(Duration::from_millis(200));
    }
    true
}

/// Whether a service at this path started before the file now there was installed.
fn predates_install(binary: &Path) -> bool {
    let Ok(file) = std::fs::metadata(binary) else {
        return false;
    };
    let Ok(listing) = Command::new("/bin/ps").args(["-axo", "etime=,command="]).output() else {
        return false;
    };
    let now = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |time| time.as_secs());
    // When the file's status changed: a copy keeps the build's modification time.
    let installed = now.saturating_sub(u64::try_from(file.ctime()).unwrap_or(0));
    service_age(&String::from_utf8_lossy(&listing.stdout), binary).is_some_and(|age| age > installed)
}

/// Seconds the longest-running `<binary> serve` has run, from `ps`'s `[[dd-]hh:]mm:ss`.
fn service_age(listing: &str, binary: &Path) -> Option<u64> {
    let service = format!("{} serve", binary.display());
    listing
        .lines()
        .filter_map(|line| line.trim_start().split_once(' '))
        .filter(|(_, command)| command.trim_start().starts_with(&service))
        .filter_map(|(elapsed, _)| {
            let (days, clock) = elapsed.split_once('-').unwrap_or(("0", elapsed));
            let seconds = clock
                .split(':')
                .try_fold(0, |total, part| Some(total * 60 + part.parse::<u64>().ok()?))?;
            Some(days.parse::<u64>().ok()? * 86_400 + seconds)
        })
        .max()
}

fn running_version(port: u16) -> Option<String> {
    let address = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
    let mut stream = TcpStream::connect_timeout(&address, super::PROBE_TIMEOUT).ok()?;
    stream.set_read_timeout(Some(REPLY_TIMEOUT)).ok()?;
    let request =
        format!("GET /health HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n");
    stream.write_all(request.as_bytes()).ok()?;
    let mut reply = String::new();
    stream.take(4096).read_to_string(&mut reply).ok()?;
    version_in(&reply)
}

fn version_in(reply: &str) -> Option<String> {
    let (_, body) = reply.split_once("\r\n\r\n")?;
    let health: serde_json::Value = serde_json::from_str(body).ok()?;
    Some(health.get("version")?.as_str()?.to_owned())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_the_version_a_service_reports() {
        let listener = std::net::TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        let port = listener.local_addr().unwrap().port();
        let server = std::thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let mut request = [0; 512];
            let _ = stream.read(&mut request).unwrap();
            stream
                .write_all(b"HTTP/1.1 200 OK\r\n\r\n{\"status\":\"ok\",\"version\":\"0.3.9\"}")
                .unwrap();
        });
        assert_eq!(running_version(port).as_deref(), Some("0.3.9"));
        server.join().unwrap();
    }

    #[test]
    fn reads_how_long_this_copy_s_service_has_run() {
        let binary = Path::new("/Applications/A B.app/backend/cos");
        let listing = "   00:05 /other/cos serve\n\
                       01-02:03:04 /Applications/A B.app/backend/cos serve\n\
                          09:59 /Applications/A B.app/backend/cos internal api-token\n";
        assert_eq!(service_age(listing, binary), Some(93_784));
        assert_eq!(service_age("   00:05 /other/cos serve\n", binary), None);
    }

    #[test]
    fn another_program_on_the_port_has_no_version() {
        for reply in ["", "HTTP/1.1 200 OK\r\n\r\n<html>", "HTTP/1.1 200 OK\r\n\r\n{\"a\":1}"] {
            assert_eq!(version_in(reply), None);
        }
    }

    #[test]
    fn a_shell_without_a_bundled_service_stops_nothing() {
        // The test binary is not in an app bundle, like `tauri dev`.
        assert!(!stop_outdated(1));
    }
}
