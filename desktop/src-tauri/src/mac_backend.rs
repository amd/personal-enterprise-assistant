// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//! What the Windows installer does to a running service, done at launch on macOS.
//!
//! Replacing the app in Applications leaves the previous version's service
//! running, out of files that no longer exist. The new app stops it and lets
//! the normal startup path start its own.

use std::io::{Read, Write};
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::path::PathBuf;
use std::process::Command;
use std::time::{Duration, Instant};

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

/// Stop a service of another version. True once the port is free again.
pub fn stop_outdated(port: u16) -> bool {
    let bundled = std::env::current_exe()
        .ok()
        .and_then(|executable| super::colocated_backend(&executable));
    let (Some(binary), Some(running)) = (bundled, running_version(port)) else {
        return false;
    };
    if running == env!("CARGO_PKG_VERSION") {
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
