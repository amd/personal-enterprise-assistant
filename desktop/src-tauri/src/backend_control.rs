// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

use std::io;
use std::path::PathBuf;
use std::process::{Child, Command};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tauri::{AppHandle, Manager, State};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};

#[derive(Default)]
pub(crate) struct BackendControl {
    pub(crate) child: Mutex<Option<Child>>,
    closing: AtomicBool,
    stop_requested: AtomicBool,
    stop_lock: Mutex<()>,
}

impl BackendControl {
    pub(crate) fn autostart_cancelled(&self) -> bool {
        self.closing.load(Ordering::Acquire) || self.stop_requested.load(Ordering::Acquire)
    }

    fn child_running(&self) -> Result<bool, String> {
        let mut child = self.child.lock().unwrap();
        match child.as_mut() {
            Some(process) => process
                .try_wait()
                .map(|status| status.is_none())
                .map_err(|error| error.to_string()),
            None => Ok(false),
        }
    }

    fn stop(&self, port: u16) -> Result<(), String> {
        self.stop_requested.store(true, Ordering::Release);
        let _stop = self.stop_lock.lock().unwrap();
        // The desktop can close while its own child is still starting.
        let startup_deadline = Instant::now() + Duration::from_secs(30);
        while !super::is_backend_listening(port) {
            if !self.child_running()? {
                return Ok(());
            }
            if Instant::now() >= startup_deadline {
                return Err("The backend did not become ready to receive a stop request.".into());
            }
            std::thread::sleep(Duration::from_millis(200));
        }

        let mut command = Command::new(super::resolve_cos_binary());
        command.args(["internal", "shutdown-backend"]);
        command.env("COS_API_PORT", port.to_string());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            command.creation_flags(super::CREATE_NO_WINDOW);
        }
        let output = command.output().map_err(|error| error.to_string())?;
        if !output.status.success() && super::is_backend_listening(port) {
            return Err(String::from_utf8_lossy(&output.stderr).trim().to_string());
        }

        let deadline = Instant::now() + Duration::from_secs(20);
        while super::is_backend_listening(port) || self.child_running()? {
            if Instant::now() >= deadline {
                return Err("The backend did not finish stopping. Try again in a moment.".into());
            }
            std::thread::sleep(Duration::from_millis(200));
        }
        Ok(())
    }
}

fn preference_path(app: &AppHandle) -> Result<PathBuf, String> {
    let filename = if cfg!(debug_assertions) {
        "dev-stop-backend-on-close"
    } else {
        "stop-backend-on-close"
    };
    app.path()
        .app_config_dir()
        .map(|directory| directory.join(filename))
        .map_err(|error| error.to_string())
}

fn stop_on_close(app: &AppHandle) -> Result<bool, String> {
    match std::fs::read_to_string(preference_path(app)?) {
        Ok(value) => Ok(value.trim() == "true"),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(cfg!(debug_assertions)),
        Err(error) => Err(error.to_string()),
    }
}

#[derive(serde::Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct BackendControls {
    running: bool,
    stop_on_close: bool,
    development: bool,
}

#[tauri::command]
pub(crate) async fn backend_controls(app: AppHandle) -> Result<BackendControls, String> {
    tauri::async_runtime::spawn_blocking(move || {
        Ok(BackendControls {
            running: super::is_backend_listening(super::backend_port()),
            stop_on_close: stop_on_close(&app)?,
            development: cfg!(debug_assertions),
        })
    })
    .await
    .map_err(|error| error.to_string())?
}

#[tauri::command]
pub(crate) fn set_stop_backend_on_close(app: AppHandle, enabled: bool) -> Result<(), String> {
    let path = preference_path(&app)?;
    let directory = path
        .parent()
        .ok_or("Missing application configuration directory.")?;
    std::fs::create_dir_all(directory).map_err(|error| error.to_string())?;
    let temporary = path.with_extension("tmp");
    std::fs::write(&temporary, enabled.to_string()).map_err(|error| error.to_string())?;
    std::fs::rename(temporary, path).map_err(|error| error.to_string())
}

#[tauri::command]
pub(crate) async fn stop_backend(control: State<'_, Arc<BackendControl>>) -> Result<(), String> {
    let control = Arc::clone(control.inner());
    tauri::async_runtime::spawn_blocking(move || control.stop(super::backend_port()))
        .await
        .map_err(|error| error.to_string())?
}

/// Quit from the Dock, or a logout, ends the app without going through `close`.
/// Only asks: macOS is waiting for this process, and the service stops on its own.
#[cfg(target_os = "macos")]
pub(crate) fn stop_at_exit(app: &AppHandle) {
    let control = app.state::<Arc<BackendControl>>();
    if control.closing.swap(true, Ordering::AcqRel) || !stop_on_close(app).unwrap_or(false) {
        return;
    }
    let requested = Command::new(super::resolve_cos_binary())
        .args(["internal", "shutdown-backend"])
        .env("COS_API_PORT", super::backend_port().to_string())
        .spawn();
    if let Err(error) = requested {
        super::diagnostics::record(
            "backend.stop_on_close_failed",
            serde_json::json!({ "error": error.to_string() }),
        );
    }
}

pub(crate) fn close(app: AppHandle) {
    let control = Arc::clone(app.state::<Arc<BackendControl>>().inner());
    if control.closing.swap(true, Ordering::AcqRel) {
        return;
    }
    tauri::async_runtime::spawn_blocking(move || {
        let result = stop_on_close(&app).and_then(|enabled| {
            if enabled {
                control.stop(super::backend_port())?;
            }
            Ok(())
        });
        if let Err(error) = result {
            super::diagnostics::record(
                "backend.stop_on_close_failed",
                serde_json::json!({ "error": error }),
            );
            let close_anyway = app
                .dialog()
                .message(error)
                .title("Could not stop the backend")
                .kind(MessageDialogKind::Error)
                .buttons(MessageDialogButtons::OkCancelCustom(
                    "Close anyway".into(),
                    "Keep app open".into(),
                ))
                .blocking_show();
            if !close_anyway {
                control.closing.store(false, Ordering::Release);
                return;
            }
        }
        app.exit(0);
    });
}
