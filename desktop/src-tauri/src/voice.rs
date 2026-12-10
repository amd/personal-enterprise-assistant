// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//! The global shortcut only brings COS forward and activates its composer.
//! No other application's window, clipboard or keyboard input is accessed.

use std::str::FromStr;
use std::sync::Mutex;

use tauri::{AppHandle, Emitter, Manager, Runtime};
use tauri_plugin_global_shortcut::{GlobalShortcutExt, Shortcut, ShortcutState};

pub const HOTKEY_EVENT: &str = "voice://hotkey";

/// The accelerator currently bound, so a failed rebind can restore it.
#[derive(Default)]
pub struct BoundHotkey(Mutex<Option<String>>);

fn register<R: Runtime>(app: &AppHandle<R>, accelerator: &str) -> Result<(), String> {
    let shortcut = Shortcut::from_str(accelerator)
        .map_err(|e| format!("`{accelerator}` is not a shortcut this build can parse: {e}"))?;
    unbind(app)?;
    app.global_shortcut()
        .on_shortcut(shortcut, |app, _, event| {
            if event.state() != ShortcutState::Pressed {
                return;
            }
            if let Some(window) = app.get_webview_window("main") {
                // Only the trusted main window can receive this action. Do
                // not record at all unless showing/focusing it succeeds.
                let result = window
                    .unminimize()
                    .and_then(|_| window.show())
                    .and_then(|_| window.set_focus())
                    .and_then(|_| window.emit(HOTKEY_EVENT, ()));
                if let Err(cause) = result {
                    eprintln!("voice: could not activate the main composer: {cause}");
                }
            }
        })
        .map_err(|e| format!("Could not register `{accelerator}`: {e}"))?;
    *app.state::<BoundHotkey>().0.lock().unwrap() = Some(accelerator.to_owned());
    Ok(())
}

fn unbind<R: Runtime>(app: &AppHandle<R>) -> Result<(), String> {
    let state = app.state::<BoundHotkey>();
    let mut bound = state.0.lock().unwrap();
    if let Some(previous) = bound.as_ref() {
        let shortcut = Shortcut::from_str(previous)
            .map_err(|e| format!("Could not parse the previous shortcut: {e}"))?;
        app.global_shortcut()
            .unregister(shortcut)
            .map_err(|e| format!("Could not release `{previous}`: {e}"))?;
    }
    *bound = None;
    Ok(())
}

/// Empty means disabled. Registration failure restores the working shortcut;
/// the caller displays the refusal rather than pretending the new key works.
#[tauri::command]
pub fn rebind_hotkey(app: AppHandle, accelerator: String) -> Result<(), String> {
    if accelerator.is_empty() {
        return unbind(&app);
    }
    let previous = app.state::<BoundHotkey>().0.lock().unwrap().clone();
    let Err(failure) = register(&app, &accelerator) else {
        return Ok(());
    };
    let Some(previous) = previous else {
        return Err(failure);
    };
    match register(&app, &previous) {
        Ok(()) => Err(format!("{failure} `{previous}` is still bound.")),
        Err(restore) => Err(format!(
            "{failure} `{previous}` could not be restored either: {restore}"
        )),
    }
}
