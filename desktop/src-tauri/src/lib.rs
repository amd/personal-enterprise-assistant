// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//! The Rust host process. Three jobs beyond hosting the webview.
//!
//! The auth bridge: handing the API token to the frontend without ever
//! writing it to disk on this side, and without reimplementing Python's
//! keyring storage format in a second language. See `get_api_token` below.
//!
//! Dictation's system-level half, in `voice`: a global hotkey that has to
//! fire while a *different* application is focused, which a webview key
//! listener cannot see.
//!
//! And starting the backend when nothing else has -- see `ensure_backend`. The
//! app used to assume `cos serve` was already running, because a Windows logon
//! task (`service.py`) was supposed to have started it. On a machine where that
//! task cannot run -- corporate endpoint security blocking the windowless
//! `cosw.exe` it launches is the case that prompted this -- the window opened,
//! every view spun a skeleton for 45 seconds, and the whole app then said
//! "Start it with `cos serve`". Nothing here replaces the logon task, which is
//! still what runs the 7am briefing with no window open; this only makes the
//! *app* stop depending on it.

mod backend_control;
mod diagnostics;
mod documents;
#[cfg(target_os = "macos")]
mod mac_backend;
#[cfg(target_os = "macos")]
mod mac_menu;
mod text_scale;
mod update_route;
#[cfg(any(windows, target_os = "macos"))]
mod voice;

use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::Arc;
use std::sync::Mutex;
use std::time::Duration;

#[cfg(windows)]
use std::os::windows::process::CommandExt;

// CREATE_NO_WINDOW. Spawning a console subprocess from a GUI app otherwise
// flashes a black window for a frame, which the user would see every time
// this fires.
#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

struct TokenCache(Mutex<Option<String>>);

/// The label of the window whose closing ends the application.
const MAIN_LABEL: &str = "main";

/// Which window's closing ends the application.
///
/// Closing the main window ends the desktop host, including its shortcut.
///
/// **Dev vs. bundle.** `AppHandle::exit(0)` ends in `std::process::exit` -- no
/// destructors, no WebView2 teardown. Under `tauri dev` the CLI parent reaps
/// the process tree, which hides that. A packaged build (M9) has no such
/// parent, so confirm there that no `msedgewebview2.exe` is orphaned holding
/// the user-data-dir lock -- an orphan there surfaces a week later as "the
/// dictation hotkey does nothing", not as a crash.
fn closing_should_exit(label: &str) -> bool {
    label == MAIN_LABEL
}

/// Where to find the `cos` CLI, in the order that makes sense for how this
/// binary is actually run today.
///
/// There is deliberately no attempt to read Windows Credential Manager
/// directly from Rust. Python's `keyring` library owns an on-disk format
/// this project does not control and has never documented; a second,
/// independent implementation of that format in Rust would be exactly the
/// kind of cross-language guessing that has broken silently elsewhere in
/// this codebase. Shelling out to the CLI that already knows how to read it
/// correctly is slower by a few milliseconds and cannot drift out of sync
/// with itself.
/// Dev convenience: `CARGO_MANIFEST_DIR` is baked in at compile time as
/// `<repo>/desktop/src-tauri`, so this resolves regardless of the process's
/// actual working directory at runtime. A `fn` rather than inlined so the
/// test module can compute the same path -- a worktree that has run `uv
/// sync` genuinely has a `.venv` here, and the test needs to know that to
/// avoid tripping over the real one on disk.
/// Compiled in every profile but only *called* in a debug one (see
/// `resolve_cos_binary`) and by the tests, which are themselves a debug build.
#[cfg_attr(not(debug_assertions), allow(dead_code))]
fn dev_venv_path() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("..")
        .join(".venv")
        .join(if cfg!(windows) { "Scripts" } else { "bin" })
        .join(COS_NAME)
}

const COS_NAME: &str = if cfg!(windows) { "cos.exe" } else { "cos" };

pub(crate) fn resolve_cos_binary() -> PathBuf {
    if let Ok(over_ride) = std::env::var("COS_BIN") {
        return PathBuf::from(over_ride);
    }

    // **Debug builds only**, and that gate is the fix for a real failure. The
    // path is baked in at compile time, so a *packaged* app built on a
    // developer's machine preferred that developer's checkout over the install
    // it shipped beside -- on any machine that happened to have the repo at the
    // same place. Harmless while this only fetched a token; not harmless once
    // `ensure_backend` started running the whole backend through it.
    //
    // Measured: the installed 0.1.28 app ran `cos serve` out of the working
    // tree, which resolves `bundle_root()` to the checkout's
    // `resources/lemonade` (`api/paths.py`) and so served the stock Lemonade
    // 2026.39.1 instead of the AMD-patched 2026.42.0 the installer had just
    // staged -- missing the CA fix, with `cos doctor` reporting `lemonade
    // sidecar: ok` throughout. It also kept `.venv\Scripts\cos.exe` locked,
    // which is what made `cargo test`'s own `resolve_cos_binary` cases fail.
    //
    // `tauri dev` is a debug build, so the developer convenience this existed
    // for is untouched; a packaged build wanting a checkout sets `COS_BIN`.
    #[cfg(debug_assertions)]
    {
        let dev_venv = dev_venv_path();
        if dev_venv.exists() {
            return dev_venv;
        }
    }

    // The complete installer owns the backend beside the shell. It must win
    // over the old separately installed venv after an upgrade.
    if let Ok(executable) = std::env::current_exe() {
        if let Some(binary) = colocated_backend(&executable) {
            return binary;
        }
    }

    // Packaged install: `install.ps1` lays the venv at
    // `%LOCALAPPDATA%\ChiefOfStaff\runtime\Scripts\cos.exe` and does not add
    // it to PATH (a PATH edit would not reach an already-running Explorer
    // anyway). This only covers that *default* root -- `install.ps1 -Root`
    // can put it somewhere else, which is exactly what `COS_BIN` above is
    // for. Not exhaustive by design.
    if let Ok(local_app_data) = std::env::var("LOCALAPPDATA") {
        let installed = PathBuf::from(local_app_data)
            .join("ChiefOfStaff")
            .join("runtime")
            .join("Scripts")
            .join("cos.exe");
        if installed.exists() {
            return installed;
        }
    }

    // Last resort: an installed CLI on PATH, or a declared sidecar.
    PathBuf::from("cos")
}

fn colocated_backend(executable: &Path) -> Option<PathBuf> {
    let directory = executable.parent()?;
    // A macOS bundle keeps the shell in Contents/MacOS and its data beside it.
    let directory = if cfg!(target_os = "macos") {
        directory.parent()?.join("Resources")
    } else {
        directory.to_path_buf()
    };
    let binary = directory.join("backend").join(COS_NAME);
    binary.is_file().then_some(binary)
}

/// The port `cos serve` will bind, read the way the backend itself reads it.
///
/// Not a bare literal, and the reason is specific: `scripts/instance.py` moves
/// a worktree off the default port by rewriting `api.ts`, `vite.config.ts` and
/// `tauri.conf.json` -- it does *not* rewrite this crate. A hardcoded 8765 here
/// would be the one copy that never moves, so every non-primary worktree would
/// probe a sibling's backend and, finding none, start one on the *primary's*
/// port out of this worktree's `.venv`. Reading the environment instead also
/// makes the spawned child's port equal the probed port for free, since it
/// inherits this process's environment.
///
/// `COS_API_PORT` is the whole truth rather than an approximation of it:
/// `Settings` is pydantic-settings with `env_prefix="COS_"` (`config.py`), and
/// `api_port` is not among the keys anything restores from the database.
fn backend_port() -> u16 {
    const DEFAULT: u16 = 8765; // config.py: `api_port`
    std::env::var("COS_API_PORT")
        .ok()
        .and_then(|raw| raw.trim().parse::<u16>().ok())
        .filter(|port| *port != 0)
        .unwrap_or(DEFAULT)
}

/// Bounds a pathological case only. A closed loopback port refuses immediately;
/// this exists for a filter that drops rather than resets.
const PROBE_TIMEOUT: Duration = Duration::from_millis(400);

/// Is anything accepting connections on the API port?
///
/// A connect, deliberately not a `bind`. `scripts/instance.py` probes by
/// binding, which is right in its context and would be an own-goal here:
/// `TcpListener::bind` on Windows sets no `SO_REUSEADDR`, so for the
/// milliseconds we held the port, a real `cos serve` binding at that instant
/// would fail with `WinError 10048`. A probe must not cause the outage it is
/// checking for.
///
/// `Ipv4Addr::LOCALHOST` rather than the string `"localhost"`, which can
/// resolve `::1` first and report nothing there against a v4-only listener --
/// and the backend binds `127.0.0.1` only (`config.py: api_host`).
///
/// A connect rather than `GET /health`: `/health` is auth-free and would work,
/// but it means hand-rolling a request, a read with its own timeout and a
/// status-line parse -- three new failure modes to answer a question this
/// already answers. "There but unhealthy" is the frontend banner's job, not
/// this function's.
fn is_backend_listening(port: u16) -> bool {
    let addr = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
    TcpStream::connect_timeout(&addr, PROBE_TIMEOUT).is_ok()
}

/// The command, split out from the spawn so a test can assert its shape.
fn serve_command(binary: &Path) -> Command {
    let mut command = Command::new(binary);
    // Bare `serve`, with no `--port`: byte-for-byte the logon task's own
    // invocation (`service.py`'s `<Arguments>serve</Arguments>`), so there is
    // one shape of `cos serve` to reason about rather than two. The port comes
    // from the inherited environment, which is what keeps it equal to the port
    // `backend_port` just probed. The scheduler is left on -- the user this
    // exists for has no working logon task, so this process *is* the service,
    // and `--no-scheduler` would quietly cost them the 7am briefing.
    command.args(["serve"]);

    // Load-bearing, not hygiene. Inheriting handles from a GUI process that has
    // no console is the same family as the `cosw.exe`/`isatty` problem already
    // documented in `cli.py: serve`. A pipe would be worse than either: nobody
    // reads it, it fills at 64 KB, and the server blocks mid-request. NUL is a
    // real handle, so `sys.stdout` is a file rather than `None`. Nothing is
    // lost -- `setup_file_logging` already writes the diagnostics.
    command.stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());

    #[cfg(windows)]
    command.creation_flags(CREATE_NO_WINDOW);

    command
}

fn start_backend(control: &backend_control::BackendControl) -> Result<u32, String> {
    let mut started = control.child.lock().unwrap();
    if control.autostart_cancelled() {
        return Err("Backend startup was cancelled.".into());
    }

    let binary = resolve_cos_binary();
    diagnostics::record("backend.spawn", serde_json::json!({ "binary": binary }));
    serve_command(&binary)
        .spawn()
        .map(|child| {
            let pid = child.id();
            *started = Some(child);
            pid
        })
        .map_err(|e| {
            diagnostics::record(
                "backend.spawn_error",
                serde_json::json!({
                    "os_error": e.raw_os_error(), "kind": format!("{:?}", e.kind())
                }),
            );
            format!(
                "autostart: could not start {} -- {e}. Set COS_BIN if `cos` is \
                 installed somewhere else.",
                binary.display()
            )
        })
}

#[derive(Debug, PartialEq, Eq)]
enum Autostart {
    AlreadyRunning,
    Started,
    CouldNotStart,
}

/// How long to wait for someone else's backend before starting our own.
///
/// **Not one probe.** The measurement in `api.ts`'s own comment is the logon
/// task starting at 13:37:21 and the app at 13:37:33, with `cos serve` needing
/// "tens of seconds to bind". A single probe at launch would therefore spawn a
/// duplicate on every *healthy* boot -- the common case, not a rare race. This
/// window covers a pre-existing server taking ~27s from its own start, and
/// still leaves most of the frontend's 45s budget for one we do start.
const GRACE_ATTEMPTS: u32 = 16;
const GRACE_GAP: Duration = Duration::from_secs(1);

/// The decision, with both effects injected so it is testable with no sockets
/// and no subprocess.
///
/// The grace period makes a duplicate rare; it cannot make one impossible, and
/// the duplicate has to stay survivable regardless. What a loser actually does
/// is worth knowing: uvicorn runs `lifespan.startup()` *before* it binds, so it
/// genuinely starts the scheduler and the Lemonade supervisor and then tears
/// them down again.
fn ensure_backend(
    mut listening: impl FnMut() -> bool,
    start: impl FnOnce() -> Result<u32, String>,
    attempts: u32,
    gap: Duration,
) -> Autostart {
    for attempt in 0..attempts.max(1) {
        if listening() {
            return Autostart::AlreadyRunning;
        }
        // Not after the last probe: that would be a second of dead time before
        // a spawn we have already decided on.
        if attempt + 1 < attempts {
            std::thread::sleep(gap);
        }
    }

    match start() {
        Ok(pid) => {
            diagnostics::record("backend.started", serde_json::json!({ "pid": pid }));
            eprintln!("autostart: started the service (pid {pid})");
            Autostart::Started
        }
        Err(message) => {
            diagnostics::record("backend.spawn_failed", serde_json::json!({}));
            // Reported, never fatal -- the same shape as `voice::register`'s
            // failure below. The frontend's existing "Could not reach the
            // Chief of Staff service" banner is the fallback, and it already
            // says the right sentence.
            eprintln!("{message}");
            Autostart::CouldNotStart
        }
    }
}

/// Probe-and-maybe-spawn, off the startup path.
///
/// A detached `std::thread` rather than `tauri::async_runtime`: this runs
/// before `Builder::default()`, and lazily initialising a global tokio runtime
/// that early is an ordering subtlety with nothing to gain. The process
/// outlives the thread -- `Builder::run` blocks for the application's lifetime.
fn autostart_backend_in_background(control: Arc<backend_control::BackendControl>) {
    // One documented opt-out, for worktrees driven by `scripts/instance.py`
    // where the app may not carry the matching `COS_API_PORT` and would
    // otherwise start a server on the primary instance's port out of this
    // worktree's `.venv`.
    //
    // Deliberately not `cfg(debug_assertions)`-gated: a startup path that never
    // runs in development is how this class of bug hides in the first place.
    if std::env::var("COS_NO_AUTOSTART").is_ok_and(|v| !v.trim().is_empty() && v != "0") {
        diagnostics::record("backend.autostart_disabled", serde_json::json!({}));
        eprintln!("autostart: disabled by COS_NO_AUTOSTART");
        return;
    }

    let port = backend_port();
    std::thread::spawn(move || {
        diagnostics::record("backend.probe_start", serde_json::json!({ "port": port }));
        // The grace period is for a service starting at login beside the app.
        // On macOS there is none to wait for until its login agent exists.
        #[cfg(target_os = "macos")]
        let attempts = if mac_backend::stop_outdated(port) || !mac_backend::login_agent_registered()
        {
            1
        } else {
            GRACE_ATTEMPTS
        };
        #[cfg(not(target_os = "macos"))]
        let attempts = GRACE_ATTEMPTS;
        let outcome = ensure_backend(
            || is_backend_listening(port),
            || start_backend(&control),
            attempts,
            GRACE_GAP,
        );
        diagnostics::record(
            "backend.probe_end",
            serde_json::json!({ "outcome": format!("{outcome:?}") }),
        );
    });
}

fn fetch_token_blocking() -> Result<String, String> {
    let binary = resolve_cos_binary();
    let mut command = Command::new(&binary);
    command.args(["internal", "api-token"]);

    #[cfg(windows)]
    command.creation_flags(CREATE_NO_WINDOW);

    let output = command.output().map_err(|e| {
        diagnostics::record(
            "auth.bridge_spawn_failed",
            serde_json::json!({
                "os_error": e.raw_os_error(), "kind": format!("{:?}", e.kind())
            }),
        );
        format!(
            "Could not run {}: {e}. Looked for the installed backend, then \
             for `cos` on PATH. If it's installed somewhere else, set COS_BIN \
             to its full path.",
            binary.display()
        )
    })?;
    diagnostics::record(
        "auth.bridge_process_exit",
        serde_json::json!({
            "exit_code": output.status.code(), "stderr_bytes": output.stderr.len()
        }),
    );

    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Err(format!("`cos internal api-token` failed: {stderr}"));
    }

    let token = String::from_utf8(output.stdout)
        .map_err(|_| "Token output was not valid UTF-8".to_string())?
        .trim()
        .to_string();
    if token.is_empty() {
        return Err("`cos internal api-token` returned nothing".to_string());
    }
    Ok(token)
}

#[tauri::command]
async fn get_api_token(cache: tauri::State<'_, TokenCache>) -> Result<String, String> {
    diagnostics::record("auth.bridge_start", serde_json::json!({}));
    if let Some(token) = cache.0.lock().unwrap().clone() {
        diagnostics::record("auth.bridge_cached", serde_json::json!({}));
        return Ok(token);
    }
    let result = tauri::async_runtime::spawn_blocking(fetch_token_blocking)
        .await
        .map_err(|e| format!("Token fetch task panicked: {e}"))
        .and_then(|result| result);
    diagnostics::record(
        "auth.bridge_end",
        serde_json::json!({ "success": result.is_ok() }),
    );
    let token = result?;
    *cache.0.lock().unwrap() = Some(token.clone());
    Ok(token)
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
/// Open at 90% of the monitor's height, keeping the configured width.
///
/// The chat rail is the surface that benefits from height, and the fixed 800
/// in `tauri.conf.json` wastes most of a modern display. A taller literal
/// there is not the fix: it is one number for every machine, and anything
/// chosen for a desktop is taller than the screen on a 1366x768 laptop, where
/// the window would open with its lower edge off-screen and `minHeight` would
/// not save it. So the size is computed per monitor at startup.
///
/// `current_monitor()` is used rather than `primary_monitor()` so a window
/// restored onto a second display is sized for *that* display.
///
/// **Height is taken from the monitor's full height, not its work area.** 90%
/// already leaves room for a normal taskbar, and `available_monitors()` does
/// not expose a work area on every platform, so deriving one would mean
/// guessing the taskbar's size. Width is deliberately untouched -- the layout
/// is three fixed-ish columns and gains nothing from being wider.
///
/// Every failure here is non-fatal and silent by design: an odd monitor
/// configuration should open the window at its configured size, never prevent
/// it from opening at all.
fn size_main_window(app: &tauri::AppHandle) {
    use tauri::{LogicalSize, Manager, Size};

    let Some(window) = app.get_webview_window(MAIN_LABEL) else {
        return;
    };
    let Ok(Some(monitor)) = window.current_monitor() else {
        return;
    };

    // Physical pixels divided by the scale factor, because the window API
    // takes logical units -- on a 150% display the two differ by half again,
    // and sizing in physical pixels would open a window far taller than the
    // screen.
    let scale = monitor.scale_factor();
    let monitor_height = f64::from(monitor.size().height) / scale;
    let height = (monitor_height * 0.90).round();

    let Ok(current) = window.inner_size() else {
        return;
    };
    let width = f64::from(current.width) / scale;

    if window
        .set_size(Size::Logical(LogicalSize { width, height }))
        .is_ok()
    {
        // Re-centre: growing a window only moves its bottom edge, so a window
        // that was centred for 800px sits low once it is 932.
        let _ = window.center();
    }
}

pub fn run() {
    diagnostics::init();
    // Before the builder rather than inside `.setup`, and deliberately so. The
    // only `.setup` in this file is on the Windows and macOS branch below;
    // adding a second one to the other branch is the exact drift the
    // `invoke_handler` comment warns about, and chaining one on the *shared*
    // builder is worse -- the windows branch's `.setup` would silently replace
    // it, taking the dictation hotkey and the window sizing with it. Nothing
    // here wants an `AppHandle`, so the question never has to be asked: one
    // call site, both platforms, by construction. It is also the only place
    // this is visible, since nothing in `cargo test` builds a `tauri::Builder`.
    let backend_control = Arc::new(backend_control::BackendControl::default());
    autostart_backend_in_background(Arc::clone(&backend_control));

    let mut builder = tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_process::init())
        .manage(TokenCache(Mutex::new(None)))
        .manage(backend_control)
        .manage(documents::WatchedFolders::default())
        // Chained here, on the shared builder, rather than on either `#[cfg]`
        // branch below: one registration covers both platforms, and the
        // alternative is the exact drift the `invoke_handler` comment below
        // already warns about -- with `platforms: [windows]` a missed
        // registration on the other branch would be invisible here forever.
        .on_window_event(|window, event| {
            use tauri::Manager;

            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                if closing_should_exit(window.label()) {
                    api.prevent_close();
                    backend_control::close(window.app_handle().clone());
                }
            }
        })
        .on_page_load(|_, payload| {
            diagnostics::record(
                "webview.page_load",
                serde_json::json!({
                    "phase": format!("{:?}", payload.event())
                }),
            );
        });
    // Only packaged builds carry the signed update feed and its public key.
    #[cfg_attr(not(windows), allow(unused_mut))]
    let mut context = tauri::generate_context!();
    // macOS has no such feed yet, and the plugin cannot start without one.
    if !tauri::is_dev() && !cfg!(target_os = "macos") {
        #[cfg(windows)]
        update_route::configure(&mut context);
        let updater = tauri_plugin_updater::Builder::new().default_version_comparator(
            |installed, release| {
                update_route::is_upgrade(&installed, &release.version)
            },
        );
        builder = builder.plugin(updater.build());
    }
    if diagnostics::enabled() {
        builder = builder.plugin(
            tauri::plugin::Builder::<_, ()>::new("diagnostics")
                .js_init_script(diagnostics::INIT_SCRIPT)
                .build(),
        );
    }

    // One `invoke_handler` call per build, not two. The second would silently
    // replace the first rather than adding to it, which would take
    // `get_api_token` away and leave the frontend unable to authenticate.
    #[cfg(not(any(windows, target_os = "macos")))]
    let builder = builder.invoke_handler(tauri::generate_handler![
        get_api_token,
        backend_control::backend_controls,
        backend_control::set_stop_backend_on_close,
        backend_control::stop_backend,
        diagnostics::frontend_diagnostic,
        documents::reveal_document,
        documents::service_log_path,
        documents::open_service_log,
        documents::reveal_service_log,
        text_scale::apply_text_scale,
        update_route::update_releases_page
    ]);

    #[cfg(target_os = "macos")]
    let builder = builder
        .menu(mac_menu::build)
        .on_menu_event(|app, event| mac_menu::on_event(app, event.id().as_ref()));

    #[cfg(any(windows, target_os = "macos"))]
    let builder = builder
        // Only our main webview receives microphone permission. Windows
        // and macOS privacy controls still gate access; all other permissions
        // keep the webview's default behavior.
        .on_permission_request(|webview, kind| {
            use tauri::webview::{PermissionKind, PermissionResponse};
            if kind == PermissionKind::Microphone && webview.label() == MAIN_LABEL {
                PermissionResponse::Allow
            } else {
                PermissionResponse::Default
            }
        })
        .invoke_handler(tauri::generate_handler![
            get_api_token,
            backend_control::backend_controls,
            backend_control::set_stop_backend_on_close,
            backend_control::stop_backend,
            diagnostics::frontend_diagnostic,
            documents::reveal_document,
            documents::service_log_path,
            documents::open_service_log,
            documents::reveal_service_log,
            text_scale::apply_text_scale,
            update_route::update_releases_page,
            voice::rebind_hotkey
        ])
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .manage(voice::BoundHotkey::default())
        .setup(|app| {
            diagnostics::record("desktop.setup", serde_json::json!({}));
            // The main webview binds only after reading persisted settings,
            // so a disabled/rebound shortcut never briefly binds a default.
            size_main_window(app.handle());
            Ok(())
        });

    builder
        .build(context)
        .expect("error while running tauri application")
        .run(|_app, _event| {
            #[cfg(target_os = "macos")]
            if let tauri::RunEvent::Exit = _event {
                backend_control::stop_at_exit(_app);
            }
        });
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::OnceLock;

    // `resolve_cos_binary` reads two pieces of global, mutable state --
    // process env vars and the filesystem -- so tests that touch either must
    // not run concurrently with each other (Rust runs `#[test]`s on multiple
    // threads by default). This mutex is the serialization point; every test
    // below takes it before touching COS_BIN/LOCALAPPDATA.
    fn env_lock() -> &'static Mutex<()> {
        static LOCK: OnceLock<Mutex<()>> = OnceLock::new();
        LOCK.get_or_init(|| Mutex::new(()))
    }

    /// Locks `env_lock()`, tolerating poison from an earlier test's panic so
    /// one failure does not cascade into "every other test panicked on
    /// PoisonError" and hide what actually broke.
    fn lock_env() -> std::sync::MutexGuard<'static, ()> {
        env_lock().lock().unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    /// `resolve_cos_binary` checks the compile-time dev `.venv` path before
    /// the installed-path and PATH fallbacks this issue adds, and that path
    /// is real on any machine that has run `uv sync` in this worktree --
    /// which includes this one. Tests of the fallbacks move it aside for
    /// their duration rather than asserting against a path that may or may
    /// not exist depending on unrelated setup.
    struct DevVenvGuard {
        path: PathBuf,
        moved_aside: Option<PathBuf>,
    }

    impl DevVenvGuard {
        fn hide() -> Self {
            let path = dev_venv_path();
            let moved_aside = if path.exists() {
                let aside = path.with_extension("exe.hidden-for-test");
                std::fs::rename(&path, &aside).unwrap();
                Some(aside)
            } else {
                None
            };
            Self { path, moved_aside }
        }
    }

    impl Drop for DevVenvGuard {
        fn drop(&mut self) {
            if let Some(aside) = &self.moved_aside {
                std::fs::rename(aside, &self.path).unwrap();
            }
        }
    }

    struct EnvGuard {
        key: &'static str,
        previous: Option<String>,
    }

    impl EnvGuard {
        fn set(key: &'static str, value: &std::path::Path) -> Self {
            let previous = std::env::var(key).ok();
            std::env::set_var(key, value);
            Self { key, previous }
        }

        fn unset(key: &'static str) -> Self {
            let previous = std::env::var(key).ok();
            std::env::remove_var(key);
            Self { key, previous }
        }

        /// `set` takes a `Path` because every caller before `COS_API_PORT` was
        /// setting one. This is the same guard for a plain string value.
        fn set_raw(key: &'static str, value: &str) -> Self {
            let previous = std::env::var(key).ok();
            std::env::set_var(key, value);
            Self { key, previous }
        }
    }

    impl Drop for EnvGuard {
        fn drop(&mut self) {
            match &self.previous {
                Some(v) => std::env::set_var(self.key, v),
                None => std::env::remove_var(self.key),
            }
        }
    }

    #[test]
    fn resolves_installed_path_under_local_app_data_when_not_on_path() {
        let _lock = lock_env();
        let _dev_venv = DevVenvGuard::hide();
        let _cos_bin = EnvGuard::unset("COS_BIN");

        let tmp = std::env::temp_dir().join(format!(
            "cos-test-local-app-data-{}",
            std::process::id()
        ));
        let scripts_dir = tmp.join("ChiefOfStaff").join("runtime").join("Scripts");
        std::fs::create_dir_all(&scripts_dir).unwrap();
        let cos_exe = scripts_dir.join("cos.exe");
        std::fs::write(&cos_exe, b"not a real binary, just needs to exist").unwrap();

        let _local_app_data = EnvGuard::set("LOCALAPPDATA", &tmp);

        let resolved = resolve_cos_binary();

        std::fs::remove_dir_all(&tmp).ok();

        assert_eq!(resolved, cos_exe);
    }

    #[test]
    fn finds_the_backend_shipped_with_the_app() {
        let root = std::env::temp_dir().join(format!("cos-test-bundle-{}", std::process::id()));
        let (shell, data) = if cfg!(target_os = "macos") {
            (root.join("Contents/MacOS"), root.join("Contents/Resources"))
        } else {
            (root.clone(), root.clone())
        };
        let binary = data.join("backend").join(COS_NAME);
        std::fs::create_dir_all(binary.parent().unwrap()).unwrap();
        assert_eq!(colocated_backend(&shell.join("desktop")), None);
        std::fs::write(&binary, b"").unwrap();
        let found = colocated_backend(&shell.join("desktop"));
        std::fs::remove_dir_all(&root).ok();
        assert_eq!(found, Some(binary));
    }

    #[test]
    fn cos_bin_override_wins_even_when_installed_path_exists() {
        let _lock = lock_env();

        let tmp = std::env::temp_dir().join(format!(
            "cos-test-override-{}",
            std::process::id()
        ));
        let scripts_dir = tmp.join("ChiefOfStaff").join("runtime").join("Scripts");
        std::fs::create_dir_all(&scripts_dir).unwrap();
        std::fs::write(scripts_dir.join("cos.exe"), b"irrelevant").unwrap();

        let _local_app_data = EnvGuard::set("LOCALAPPDATA", &tmp);
        let custom = tmp.join("custom-cos.exe");
        let _cos_bin = EnvGuard::set("COS_BIN", &custom);

        let resolved = resolve_cos_binary();

        std::fs::remove_dir_all(&tmp).ok();

        assert_eq!(resolved, custom);
    }

    #[test]
    fn falls_back_to_bare_cos_when_nothing_is_installed() {
        let _lock = lock_env();
        let _dev_venv = DevVenvGuard::hide();
        let _cos_bin = EnvGuard::unset("COS_BIN");

        // A LOCALAPPDATA that exists but has no ChiefOfStaff install under it
        // -- the clean-install case #40 reproduced.
        let tmp = std::env::temp_dir().join(format!(
            "cos-test-no-install-{}",
            std::process::id()
        ));
        std::fs::create_dir_all(&tmp).unwrap();
        let _local_app_data = EnvGuard::set("LOCALAPPDATA", &tmp);

        let resolved = resolve_cos_binary();

        std::fs::remove_dir_all(&tmp).ok();

        assert_eq!(resolved, PathBuf::from("cos"));
    }

    // ---------------------------------------------------------------------
    // Starting the backend when nothing else has.
    //
    // What these cannot reach, stated here rather than discovered later:
    // `Command` exposes no getter for `creation_flags` or for its `Stdio`
    // settings, so `CREATE_NO_WINDOW` and the null handles are covered by
    // review only; that the spawned child survives the app's exit cannot be
    // asserted in-process; and nothing in `cargo test` constructs a
    // `tauri::Builder`, so the single call site in `run()` is review-only too
    // -- which is the argument for keeping it visible at the top of `run()`.
    //
    // One more, and here it is the one that matters most: `cargo test` is a
    // *debug* build, so the `#[cfg(debug_assertions)]` gate on
    // `resolve_cos_binary`'s dev-venv branch is always ON while these run. The
    // `resolve_cos_binary` tests therefore pin *debug* behaviour, and the
    // release behaviour that gate exists for -- a packaged app never
    // preferring a developer's checkout -- cannot be observed from here at
    // all. It is verified by building the package and reading which binary the
    // installed app actually spawns.
    // ---------------------------------------------------------------------

    use std::cell::Cell;
    use std::net::TcpListener;

    #[test]
    fn backend_port_defaults_to_the_python_default() {
        let _lock = lock_env();
        let _port = EnvGuard::unset("COS_API_PORT");
        assert_eq!(backend_port(), 8765);
    }

    #[test]
    fn backend_port_follows_cos_api_port() {
        let _lock = lock_env();
        let _port = EnvGuard::set_raw("COS_API_PORT", "8767");
        assert_eq!(backend_port(), 8767);
    }

    #[test]
    fn backend_port_ignores_unusable_values() {
        let _lock = lock_env();
        // A worktree with a typo'd export should probe the default rather than
        // panic, or -- worse -- probe port 0, which means "any free port".
        for junk in ["", "   ", "abc", "0", "99999", "-1"] {
            let _port = EnvGuard::set_raw("COS_API_PORT", junk);
            assert_eq!(backend_port(), 8765, "COS_API_PORT={junk:?}");
        }
    }

    #[test]
    fn probe_sees_a_listening_socket() {
        // Never calls `accept`. That is the point: a bound socket with nothing
        // servicing it is exactly the state uvicorn is in the instant it
        // binds, and the probe has to count that as "there".
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        let port = listener.local_addr().unwrap().port();

        assert!(is_backend_listening(port));
    }

    #[test]
    fn probe_reports_nothing_on_a_closed_port() {
        // Mildly environment-dependent: another process could claim the port
        // in the gap between the drop and the probe. Binding port 0 first is
        // what makes that unlikely -- the OS hands out a port nothing else is
        // using, and reuses it last.
        let port = {
            let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
            listener.local_addr().unwrap().port()
        };

        assert!(!is_backend_listening(port));
    }

    #[test]
    fn probe_gives_up_quickly_on_a_refused_port() {
        // Pins the assumption the grace loop rests on: a refused loopback
        // connect returns long before PROBE_TIMEOUT, so 16 probes cannot
        // become a 16-second stall on top of the sleeps.
        let port = {
            let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
            listener.local_addr().unwrap().port()
        };

        let started = std::time::Instant::now();
        let _ = is_backend_listening(port);
        assert!(started.elapsed() < Duration::from_secs(2));
    }

    #[test]
    fn serve_command_runs_the_resolved_binary_with_bare_serve() {
        // Guards the two things most likely to drift: a second argument
        // sneaking in, and `--port` being added in a way that would contradict
        // the port the child inherits from the environment.
        let binary = PathBuf::from(r"C:\somewhere\cos.exe");
        let command = serve_command(&binary);

        assert_eq!(command.get_program(), binary.as_os_str());
        let args: Vec<_> = command.get_args().collect();
        assert_eq!(args, ["serve"]);
    }

    #[test]
    fn does_not_start_a_second_backend_when_one_is_listening() {
        let outcome = ensure_backend(
            || true,
            || panic!("must not start a second backend"),
            GRACE_ATTEMPTS,
            Duration::ZERO,
        );
        assert_eq!(outcome, Autostart::AlreadyRunning);
    }

    #[test]
    fn waits_through_the_grace_period_before_starting_one() {
        let probes = Cell::new(0);
        let outcome = ensure_backend(
            || {
                probes.set(probes.get() + 1);
                false
            },
            || Ok(4242),
            5,
            Duration::ZERO,
        );

        assert_eq!(outcome, Autostart::Started);
        assert_eq!(probes.get(), 5);
    }

    #[test]
    fn stops_waiting_as_soon_as_the_backend_appears() {
        // The logon-task race, pinned. The task starts `cos serve` before the
        // app opens, but it needs tens of seconds to bind -- so "refused" on
        // the first probe must not mean "nothing is coming".
        let probes = Cell::new(0);
        let outcome = ensure_backend(
            || {
                probes.set(probes.get() + 1);
                probes.get() >= 3
            },
            || panic!("must not start a second backend"),
            GRACE_ATTEMPTS,
            Duration::ZERO,
        );

        assert_eq!(outcome, Autostart::AlreadyRunning);
        assert_eq!(probes.get(), 3);
    }

    #[test]
    fn a_failed_spawn_is_reported_not_fatal() {
        // No panic, no modal, no dialog: the frontend's existing banner is the
        // fallback and already says the right sentence.
        let outcome = ensure_backend(
            || false,
            || Err("no such binary".to_string()),
            2,
            Duration::ZERO,
        );
        assert_eq!(outcome, Autostart::CouldNotStart);
    }
}
