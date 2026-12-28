// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//! Revealing a cited document in the file manager.
//!
//! Answers can now cite a local deck or spec the way they cite a Teams
//! message, and a citation the user cannot act on is barely a citation. But
//! the existing path does not work and fails *silently*: every link in the UI
//! goes through Tauri's `openUrl`, whose grant (`opener:default`) covers
//! mailto, tel, http and https. A `file:///` URL is refused with nothing on
//! screen to say so.
//!
//! The obvious fix -- widen the opener to `file:` -- is the wrong one. The
//! markdown in an answer is composed by a *model*, from text it read: a mail
//! body, a Jira description, a document someone else wrote. A link in it is
//! untrusted input in the strict sense. Widening the opener would let
//! `file:///C:/Windows/System32/...exe` reach the shell's "open" verb, which
//! runs it.
//!
//! So: reveal, never open, and only inside a folder the user chose to index.
//!
//! **Reveal rather than open** puts a hard ceiling on what this can do. The
//! worst outcome of a wrong path is a File Explorer window with the wrong
//! file selected. Nothing is executed, nothing is handed to a registered
//! handler, and no document opens in an application that might itself have a
//! macro problem.
//!
//! **The allowlist** is the second layer, and it is what keeps a hallucinated
//! path from opening a window onto somewhere the user never pointed us. The
//! folders come from `cos internal watched-folders`, which reads the same
//! scopes the crawler does -- the same single-implementation argument as
//! `get_api_token`, rather than a second reading of the scopes table in Rust.

use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::Mutex;

#[cfg(windows)]
use std::os::windows::process::CommandExt;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

/// The watched folders, read once per process.
///
/// Cached because a reveal is a click and the alternative is spawning a
/// Python process on every one. The cost is that a folder added in Settings
/// is revealable after the next restart; for a list that changes about once a
/// year that is the right trade, and the crawl itself picks it up immediately
/// either way.
#[derive(Default)]
pub struct WatchedFolders(pub Mutex<Option<Vec<PathBuf>>>);

/// Turn a `file:///C:/a/b.pptx` URL into a path, or return None.
///
/// Hand-rolled rather than pulling in a URL crate for one scheme. Only the
/// two forms the backend actually produces are accepted -- `Path::as_uri` in
/// Python emits `file:///C:/...` -- and everything else is refused rather
/// than guessed at, which is the right default for a parser whose output
/// decides what the shell is pointed at.
fn path_from_file_url(raw: &str) -> Option<PathBuf> {
    // Exactly three slashes, and the strictness is the point. `file:///C:/x`
    // is a local path; `file://server/share/x` is a UNC pointing off this
    // machine, and "inside a folder you chose to index" cannot be checked
    // meaningfully against a remote host from here. Accepting both prefixes
    // and trying to tell them apart afterwards is how the first version of
    // this let the UNC form through.
    let rest = raw.strip_prefix("file:///")?;
    let decoded = percent_decode(rest)?;
    // A fourth slash is the UNC form written with the local prefix.
    if decoded.starts_with('/') || decoded.starts_with('\\') {
        return None;
    }
    if cfg!(windows) {
        Some(PathBuf::from(decoded.replace('/', "\\")))
    } else {
        // `file:///Users/...`: the third slash is the root of the path.
        Some(PathBuf::from(format!("/{decoded}")))
    }
}

/// Decode `%20` and friends. Returns None on a malformed escape rather than
/// passing the raw bytes through -- a half-decoded path is a path nobody
/// checked.
fn percent_decode(raw: &str) -> Option<String> {
    let bytes = raw.as_bytes();
    let mut out: Vec<u8> = Vec::with_capacity(bytes.len());
    let mut index = 0;
    while index < bytes.len() {
        if bytes[index] == b'%' {
            let hex = raw.get(index + 1..index + 3)?;
            out.push(u8::from_str_radix(hex, 16).ok()?);
            index += 3;
        } else {
            out.push(bytes[index]);
            index += 1;
        }
    }
    String::from_utf8(out).ok()
}

/// Is `path` inside one of `roots`?
///
/// Both sides are already canonical when this is called, which is what makes
/// a prefix comparison sound: `..` is gone, symlinks are resolved, and case
/// is normalised by the filesystem. Comparing the strings before
/// canonicalising would accept `C:\watched\..\..\Windows\System32`.
///
/// Compared component by component rather than with `starts_with` on the
/// whole path, because a string prefix also matches a *sibling* whose name
/// merely begins the same way -- `C:\Projects-private` is not inside
/// `C:\Projects`, and `Path::starts_with` is the component-wise version.
fn is_inside(path: &Path, roots: &[PathBuf]) -> bool {
    roots.iter().any(|root| path.starts_with(root))
}

fn read_folders(binary: &Path) -> Result<Vec<PathBuf>, String> {
    let mut command = Command::new(binary);
    command.args(["internal", "watched-folders"]);
    #[cfg(windows)]
    command.creation_flags(CREATE_NO_WINDOW);

    let output = command
        .output()
        .map_err(|e| format!("Could not run {}: {e}", binary.display()))?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Err(format!("`cos internal watched-folders` failed: {stderr}"));
    }
    Ok(String::from_utf8_lossy(&output.stdout)
        .lines()
        .map(str::trim)
        .filter(|line| !line.is_empty())
        // A configured folder that does not exist is dropped rather than kept
        // as a literal: an uncanonicalised root cannot be compared with a
        // canonicalised path, so keeping it would silently allowlist nothing
        // while looking like it allowlisted something.
        .filter_map(|line| std::fs::canonicalize(line).ok())
        .collect())
}

/// Select a cited document in the file manager.
///
/// Returns an error string the frontend can show. Every rejection says which
/// rule refused, because "nothing happened" is exactly the failure this
/// replaces.
/// The binary is resolved here and never taken as a parameter. A
/// `#[tauri::command]` argument is supplied by the webview, so accepting one
/// would let the untrusted side of this boundary choose which executable gets
/// run -- which is a far worse hole than the one this module exists to close.
#[tauri::command]
pub async fn reveal_document(
    url: String,
    folders: tauri::State<'_, WatchedFolders>,
) -> Result<(), String> {
    let binary = crate::resolve_cos_binary();
    let path = path_from_file_url(&url)
        .ok_or_else(|| format!("Not a local document link: {url}"))?;

    // Canonicalise *before* checking, never after. This is the step that
    // collapses `..`, and a check that ran first would be checking a path the
    // filesystem was never going to use.
    let canonical = std::fs::canonicalize(&path)
        .map_err(|_| format!("No longer on disk: {}", path.display()))?;
    if !canonical.is_file() {
        return Err(format!("Not a file: {}", display_path(&canonical)));
    }
    // A quote cannot occur in a Windows filename, so this is unreachable
    // there in practice -- and it is checked anyway because `reveal` hand-quotes the
    // path into a raw command line. Unreachable today is not the same as
    // unreachable after the next edit.
    if cfg!(windows) && canonical.to_string_lossy().contains('"') {
        return Err("Path contains a quote".to_string());
    }

    let cached = {
        let mut guard = folders.0.lock().unwrap();
        if guard.is_none() {
            *guard = Some(read_folders(&binary)?);
        }
        guard.clone().unwrap_or_default()
    };
    if !is_inside(&canonical, &cached) {
        return Err(format!(
            "{} is not inside a folder you chose to index. Add its folder in \
             Settings if this is yours.",
            canonical.display()
        ));
    }

    reveal(&canonical)
}

/// Only the service's own log can be selected. Never take a path from the webview.
#[tauri::command]
pub async fn reveal_service_log() -> Result<bool, String> {
    let Some(path) = service_log_path() else {
        return Ok(false);
    };
    if cfg!(windows) && path.contains('"') {
        return Err("Invalid log path".into());
    }
    reveal(Path::new(&path))?;
    Ok(true)
}

/// Launch the editor directly. Explorer can hang even opening the folder.
#[tauri::command]
pub async fn open_service_log() -> Result<bool, String> {
    let Some(path) = service_log_path() else {
        return Ok(false);
    };
    #[cfg(windows)]
    {
        let windows = std::env::var_os("SystemRoot").ok_or("Missing SystemRoot")?;
        Command::new(Path::new(&windows).join("System32").join("notepad.exe"))
            .arg(path)
            .spawn()
            .map_err(|e| e.to_string())?;
    }
    #[cfg(not(windows))]
    tauri_plugin_opener::open_path(path, None::<&str>).map_err(|e| e.to_string())?;
    Ok(true)
}

#[tauri::command]
pub fn service_log_path() -> Option<String> {
    let path = crate::diagnostics::data_dir().and_then(|root| live_log(&root))?;
    Some(display_path(&path))
}

fn live_log(root: &Path) -> Option<PathBuf> {
    let folder = root.join("logs");
    let path = folder.join("cos.log");
    (!folder.is_symlink() && !path.is_symlink() && path.is_file()).then_some(path)
}

/// Drop the `\\?\` that `canonicalize` adds on Windows.
///
/// Kept until the last possible moment: the extended-length form is what
/// makes the allowlist comparison exact, and it is only a problem for
/// Explorer, which does not parse it and silently opens the Documents folder
/// instead -- a wrong window with no error, which is the failure mode this
/// whole module exists to avoid.
fn display_path(path: &Path) -> String {
    let text = path.display().to_string();
    text.strip_prefix(r"\\?\").unwrap_or(&text).to_string()
}

/// The command line Explorer actually understands: bare switch, quoted path.
///
/// Measured, because every plausible form fails differently and two of them
/// fail *silently*. Against a real path with spaces in three of its segments:
///
/// | form | result |
/// |---|---|
/// | `Command::arg("/select,C:\..\x.pptx")` | no window at all |
/// | `explorer /select,C:\..\x.pptx` (unquoted) | opens an ancestor, nothing selected |
/// | `explorer /select,"C:\..\x.pptx"` | the containing folder, file selected |
///
/// The first is what shipped, and the reason is that `Command::arg` escapes
/// for the MSVC runtime: an argument containing spaces is wrapped in quotes
/// *as a whole*, producing `explorer.exe "/select,C:\...\x.pptx"`. Explorer
/// parses its own command line rather than using `argv`, so the switch
/// disappears inside the quoted token and it is left with something that is
/// neither a switch nor a path.
#[cfg_attr(not(windows), allow(dead_code))]
fn select_argument(path: &Path) -> String {
    format!("/select,\"{}\"", display_path(path))
}

#[cfg(windows)]
fn reveal(path: &Path) -> Result<(), String> {
    // `raw_arg`, not `arg`: the quoting has to be ours, because the escaping
    // `arg` applies is the thing that breaks it. Safe to hand-quote here only
    // because a `"` cannot occur in a Windows filename -- and refused above
    // anyway, so the string cannot close its own quote.
    let mut command = Command::new("explorer.exe");
    command.raw_arg(select_argument(path));
    // Explorer returns a non-zero exit code on success often enough that
    // checking it reports failures that did not happen. Spawning is the
    // outcome worth knowing about.
    command
        .spawn()
        .map(|_| ())
        .map_err(|e| format!("Could not open File Explorer: {e}"))
}

#[cfg(target_os = "macos")]
fn reveal(path: &Path) -> Result<(), String> {
    Command::new("/usr/bin/open")
        .arg("-R")
        .arg(path)
        .spawn()
        .map(|_| ())
        .map_err(|e| format!("Could not open Finder: {e}"))
}

#[cfg(not(any(windows, target_os = "macos")))]
fn reveal(path: &Path) -> Result<(), String> {
    let parent = path.parent().ok_or("No containing folder")?;
    Command::new("xdg-open")
        .arg(parent)
        .spawn()
        .map(|_| ())
        .map_err(|e| format!("Could not open the file manager: {e}"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn selects_only_the_live_service_log_even_with_diagnostics_enabled() {
        let root = std::env::temp_dir().join(format!("live-log-{}", std::process::id()));
        let dir = root.join("logs");
        std::fs::create_dir_all(&dir).unwrap();
        let log = dir.join("cos.log");
        let trace = dir.join("diagnostics-123.log");
        std::fs::write(&trace, "").unwrap();
        assert_eq!(live_log(&root), None);
        std::fs::write(&log, "").unwrap();
        assert_eq!(live_log(&root).as_ref(), Some(&log));
        std::fs::remove_file(log).unwrap();
        std::fs::remove_file(trace).unwrap();
        std::fs::remove_dir(dir).unwrap();
        std::fs::remove_dir(root).unwrap();
    }

    #[test]
    #[cfg(not(windows))]
    fn it_parses_a_posix_file_url() {
        let path = path_from_file_url("file:///Users/me/One%20Drive/A%20%22Deck%22.pptx").unwrap();
        assert_eq!(path, PathBuf::from("/Users/me/One Drive/A \"Deck\".pptx"));
        assert!(path_from_file_url("file:////server/share/x.pptx").is_none());
    }

    #[test]
    #[cfg(windows)]
    fn it_parses_a_windows_file_url() {
        let path = path_from_file_url("file:///C:/Users/me/Deck.pptx").unwrap();
        assert_eq!(path, PathBuf::from("C:\\Users\\me\\Deck.pptx"));
    }

    #[test]
    #[cfg(windows)]
    fn it_decodes_escapes() {
        // Real OneDrive paths are full of spaces, so this is the common case
        // rather than an edge one.
        let path = path_from_file_url("file:///C:/One%20Drive/A%20Deck.pptx").unwrap();
        assert_eq!(path, PathBuf::from("C:\\One Drive\\A Deck.pptx"));
    }

    #[test]
    fn it_refuses_a_malformed_escape() {
        assert!(path_from_file_url("file:///C:/a%zz/b.pptx").is_none());
    }

    #[test]
    fn it_refuses_anything_that_is_not_a_file_url() {
        for url in ["https://example.com", "javascript:alert(1)", "C:\\plain\\path"] {
            assert!(path_from_file_url(url).is_none(), "accepted {url}");
        }
    }

    #[test]
    fn it_refuses_a_unc_path() {
        assert!(path_from_file_url("file://server/share/x.pptx").is_none());
    }

    #[test]
    fn a_sibling_folder_is_not_inside() {
        // The bug a string prefix would have: these share eleven characters
        // and neither contains the other.
        let root = Path::new(if cfg!(windows) { "C:\\" } else { "/" });
        let roots = vec![root.join("Projects")];
        assert!(!is_inside(&root.join("Projects-private").join("x.pptx"), &roots));
        assert!(is_inside(&root.join("Projects").join("x.pptx"), &roots));
    }

    #[test]
    fn it_strips_the_extended_length_prefix() {
        // What `canonicalize` returns on Windows, and what Explorer cannot
        // parse. Left in place, the reveal opens the wrong folder silently.
        let extended = concat!(r"\\?\", r"C:\Projects\Deck.pptx");
        assert_eq!(display_path(Path::new(extended)), r"C:\Projects\Deck.pptx");
        assert_eq!(
            display_path(Path::new(r"C:\Projects\Deck.pptx")),
            r"C:\Projects\Deck.pptx"
        );
    }

    #[test]
    fn the_path_is_quoted_and_the_switch_is_not() {
        // The whole bug, in one assertion. `Command::arg` would have produced
        // `"/select,C:\...\A Deck.pptx"` -- switch inside the quotes -- and
        // Explorer opened nothing at all.
        let arg = select_argument(Path::new(r"C:\Projects\A Deck.pptx"));
        assert_eq!(arg, "/select,\"C:\\Projects\\A Deck.pptx\"");
        assert!(arg.starts_with("/select,\""));
    }

    #[test]
    fn the_quoted_path_has_no_extended_length_prefix() {
        // Both halves of the reveal have to agree: the allowlist compares the
        // canonical form, and Explorer is handed the plain one.
        let extended = concat!(r"\\?\", r"C:\Projects\A Deck.pptx");
        assert_eq!(
            select_argument(Path::new(extended)),
            "/select,\"C:\\Projects\\A Deck.pptx\""
        );
    }

    #[test]
    fn nothing_is_inside_an_empty_allowlist() {
        assert!(!is_inside(Path::new("C:\\anything"), &[]));
    }
}
