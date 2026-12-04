// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//! Read-only folder preflight and execute-only desktop shutdown before InstallValidate.
//! An execute-only task snapshot precedes shutdown; deferred prepare reuses it.
use std::{ffi::c_void, mem::size_of, ptr};
type Handle = *mut c_void;
#[repr(C)]
struct ProcessEntry {
    size: u32,
    usage: u32,
    pid: u32,
    heap: usize,
    module: u32,
    threads: u32,
    parent: u32,
    priority: i32,
    flags: u32,
    name: [u16; 260],
}
#[link(name = "kernel32")]
extern "system" {
    fn CreateToolhelp32Snapshot(flags: u32, pid: u32) -> Handle;
    fn Process32FirstW(snapshot: Handle, entry: *mut ProcessEntry) -> i32;
    fn Process32NextW(snapshot: Handle, entry: *mut ProcessEntry) -> i32;
    fn OpenProcess(access: u32, inherit: i32, pid: u32) -> Handle;
    fn QueryFullProcessImageNameW(
        process: Handle,
        flags: u32,
        path: *mut u16,
        size: *mut u32,
    ) -> i32;
    fn CloseHandle(handle: Handle) -> i32;
    fn TerminateProcess(process: Handle, exit_code: u32) -> i32;
    fn WaitForSingleObject(handle: Handle, milliseconds: u32) -> u32;
}
#[link(name = "msi")]
extern "system" {
    fn MsiGetPropertyW(session: u32, name: *const u16, value: *mut u16, size: *mut u32) -> u32;
    fn MsiSetPropertyW(session: u32, name: *const u16, value: *const u16) -> u32;
    fn MsiSetTargetPathW(session: u32, name: *const u16, value: *const u16) -> u32;
    fn MsiCreateRecord(fields: u32) -> u32;
    fn MsiRecordSetStringW(record: u32, field: u32, text: *const u16) -> u32;
    fn MsiProcessMessage(session: u32, kind: u32, record: u32) -> i32;
    fn MsiCloseHandle(handle: u32) -> u32;
}
struct OwnedHandle(Handle);
impl Drop for OwnedHandle {
    fn drop(&mut self) {
        unsafe {
            CloseHandle(self.0);
        }
    }
}
fn wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain(Some(0)).collect()
}
fn property(session: u32, name: &str) -> Result<String, ()> {
    let name = wide(name);
    let mut size = 0;
    unsafe {
        let status = MsiGetPropertyW(session, name.as_ptr(), ptr::null_mut(), &mut size);
        if status != 0 && status != 234 {
            return Err(());
        }
        let mut value = vec![0u16; size as usize + 1];
        size += 1;
        if MsiGetPropertyW(session, name.as_ptr(), value.as_mut_ptr(), &mut size) != 0 {
            return Err(());
        }
        Ok(String::from_utf16_lossy(&value[..size as usize]))
    }
}
fn normalized(path: &str) -> String {
    path.replace('/', "\\")
        .trim_end_matches('\\')
        .to_lowercase()
}
fn preview_migration(previous: &str, target: &str, local: &str) -> bool {
    let local = normalized(local);
    normalized(previous) == format!(r"{local}\chief of staff - preview")
        && normalized(target) == format!(r"{local}\chief of staff")
}
fn select_layout(
    local: &str,
    previous: &str,
    target: &str,
    stored: &str,
) -> (String, &'static str) {
    let canonical = format!(r"{}\Chief of Staff", local.trim_end_matches(['\\', '/']));
    let migrate = stored != "2"
        && preview_migration(previous, &canonical, local)
        && (target.is_empty()
            || normalized(target) == normalized(previous)
            || normalized(target) == normalized(&canonical));
    let target = if migrate || (target.is_empty() && previous.is_empty()) {
        canonical
    } else if target.is_empty() {
        previous.into()
    } else {
        target.into()
    };
    let layout = if migrate || stored == "2" || previous.is_empty() {
        "2"
    } else {
        "1"
    };
    (target, layout)
}
fn set_property(session: u32, name: &str, value: &str) -> Result<(), ()> {
    if unsafe { MsiSetPropertyW(session, wide(name).as_ptr(), wide(value).as_ptr()) } == 0 {
        Ok(())
    } else {
        Err(())
    }
}
fn select_directory(session: u32) -> Result<u32, ()> {
    let local = property(session, "LocalAppDataFolder")?;
    if local.is_empty() {
        return Err(());
    }
    let previous = property(session, "COS_PREVIOUS_DIR")?;
    let target = property(session, "INSTALLDIR")?;
    let stored = property(session, "COS_LAYOUT")?;
    let removing = property(session, "REMOVE")?.eq_ignore_ascii_case("ALL")
        || !property(session, "UPGRADINGPRODUCTCODE")?.is_empty();
    let (root, layout) = if removing {
        (
            if target.is_empty() {
                previous.clone()
            } else {
                target
            },
            if stored == "2" { "2" } else { "1" },
        )
    } else {
        select_layout(&local, &previous, &target, &stored)
    };
    set_property(session, "INSTALLDIR", &root)?;
    set_property(session, "COS_PAYLOAD_DIR", &root)?;
    set_property(session, "COS_LAYOUT", layout)?;
    set_registration_directory(session, &previous, &root, &local)?;
    Ok(0)
}
fn set_registration_directory(
    session: u32,
    previous: &str,
    root: &str,
    local: &str,
) -> Result<(), ()> {
    // The shipped uninstaller reads this registry value. Keep it pointing at
    // the old root until RemoveExistingProducts finishes; configure publishes
    // the new path afterward, within MSI's existing rollback transaction.
    set_property(
        session,
        "COS_REGISTRATION_DIR",
        if preview_migration(previous, root, local) {
            previous
        } else {
            root
        },
    )
}
#[no_mangle]
pub extern "system" fn CosSelectDirectory(session: u32) -> u32 {
    match std::panic::catch_unwind(|| select_directory(session)) {
        Ok(Ok(code)) => code,
        _ => 1603,
    }
}
fn owned(path: &str, root: &str, local: &str) -> bool {
    let path = normalized(path);
    let root = normalized(root);
    let local = normalized(local);
    path == format!("{root}\\desktop.exe")
        || [
            format!("{root}\\backend\\"),
            format!("{local}\\chiefofstaff\\runtime\\"),
            format!("{local}\\chiefofstaff\\lemonade\\"),
        ]
        .iter()
        .any(|prefix| path.starts_with(prefix))
}
fn running(root: &str, local: &str, desktop_only: bool) -> Result<Vec<(u32, String)>, ()> {
    let desktop = format!(r"{}\desktop.exe", normalized(root));
    unsafe {
        let snapshot = CreateToolhelp32Snapshot(2, 0);
        if snapshot as isize == -1 {
            return Err(());
        }
        let snapshot = OwnedHandle(snapshot);
        let mut entry: ProcessEntry = std::mem::zeroed();
        entry.size = size_of::<ProcessEntry>() as u32;
        let mut found = Vec::new();
        let mut more = Process32FirstW(snapshot.0, &mut entry);
        while more != 0 {
            let length = entry.name.iter().position(|c| *c == 0).unwrap_or(260);
            let name = String::from_utf16_lossy(&entry.name[..length]);
            let identifiable_name = ["desktop.exe", "cos.exe", "cosw.exe"]
                .iter()
                .any(|expected| name.eq_ignore_ascii_case(expected));
            let process = OpenProcess(0x1000, 0, entry.pid);
            if !process.is_null() {
                let process = OwnedHandle(process);
                let mut path = vec![0u16; 32768];
                let mut count = path.len() as u32;
                if QueryFullProcessImageNameW(process.0, 0, path.as_mut_ptr(), &mut count) != 0 {
                    let path = String::from_utf16_lossy(&path[..count as usize]);
                    let blocks_install = if desktop_only {
                        normalized(&path) == desktop
                    } else {
                        owned(&path, root, local)
                    };
                    if blocks_install {
                        found.push((entry.pid, path));
                    }
                } else if identifiable_name {
                    return Err(());
                }
            } else if identifiable_name
                && std::io::Error::last_os_error().raw_os_error() != Some(87)
            {
                // Never report a successful shutdown after silently skipping a
                // COS-named process whose installation path cannot be inspected.
                return Err(());
            }
            more = Process32NextW(snapshot.0, &mut entry);
        }
        found.sort();
        found.dedup();
        Ok(found)
    }
}
fn message(session: u32, kind: u32, text: &str) -> i32 {
    unsafe {
        let record = MsiCreateRecord(0);
        if record == 0 {
            return -1;
        }
        MsiRecordSetStringW(record, 0, wide(text).as_ptr());
        let result = MsiProcessMessage(session, kind, record);
        MsiCloseHandle(record);
        result
    }
}
fn preflight(session: u32) -> Result<u32, ()> {
    let root = property(session, "INSTALLDIR")?;
    let local = property(session, "LocalAppDataFolder")?;
    if root.is_empty() || local.is_empty() {
        return Err(());
    }
    let previous = property(session, "COS_PREVIOUS_DIR")?;
    set_registration_directory(session, &previous, &root, &local)?;
    if !previous.is_empty()
        && normalized(&previous) != normalized(&root)
        && !preview_migration(&previous, &root, &local)
    {
        message(session, 0x01000000, &format!(
            "Upgrade using the existing folder, or uninstall first in Windows Settings > Apps. Your data is kept."
        ));
        return Ok(1603);
    }
    // The UI's folder picker may change INSTALLDIR after initial costing.
    // Keep the mutually exclusive canonical payload tree at that same target.
    if property(session, "COS_LAYOUT")? == "2"
        && unsafe {
            MsiSetTargetPathW(
                session,
                wide("COS_PAYLOAD_DIR").as_ptr(),
                wide(&root).as_ptr(),
            )
        } != 0
    {
        return Err(());
    }
    Ok(0)
}
fn stop_process(pid: u32, expected_path: &str) -> Result<(), ()> {
    unsafe {
        // Request termination rights only after enumeration matched an owned path.
        // Keep query and termination on the same handle to guard against PID reuse.
        let process = OpenProcess(0x1000 | 0x00100000 | 0x0001, 0, pid);
        if process.is_null() {
            return if std::io::Error::last_os_error().raw_os_error() == Some(87) {
                Ok(()) // Already exited and its PID no longer exists.
            } else {
                Err(())
            };
        }
        let process = OwnedHandle(process);
        if WaitForSingleObject(process.0, 0) == 0 {
            return Ok(());
        }
        let mut path = vec![0u16; 32768];
        let mut count = path.len() as u32;
        if QueryFullProcessImageNameW(process.0, 0, path.as_mut_ptr(), &mut count) == 0 {
            return if WaitForSingleObject(process.0, 0) == 0 {
                Ok(())
            } else {
                Err(())
            };
        }
        if normalized(&String::from_utf16_lossy(&path[..count as usize]))
            != normalized(expected_path)
        {
            return Ok(()); // The PID now belongs to something else. Never stop it.
        }
        // TerminateProcess is asynchronous. Only report success after it exits;
        // a concurrent natural exit can make TerminateProcess return access denied.
        TerminateProcess(process.0, 0);
        if WaitForSingleObject(process.0, 15000) == 0 {
            Ok(())
        } else {
            Err(())
        }
    }
}
fn close_application(session: u32) -> Result<u32, ()> {
    let code = preflight(session)?;
    if code != 0 {
        return Ok(code);
    }
    let root = property(session, "INSTALLDIR")?;
    let local = property(session, "LocalAppDataFolder")?;
    let previous = property(session, "COS_PREVIOUS_DIR")?;
    // CosSnapshot has saved task state before this action. Stop all owned files
    // before InstallValidate/Restart Manager can prompt or shut down the backend.
    for _ in 0..3 {
        let mut found = running(&root, &local, false)?;
        if !previous.is_empty() && normalized(&previous) != normalized(&root) {
            found.extend(running(&previous, &local, false)?);
            found.sort();
            found.dedup();
        }
        if found.is_empty() {
            return Ok(0);
        }
        if previous.is_empty()
            && found
                .iter()
                .any(|(_, path)| normalized(path).starts_with(&(normalized(&root) + "\\")))
        {
            message(session, 0x01000000,
                "A process is running from the selected folder, but it is not a registered Chief of Staff installation. Choose another folder or close that application before running setup again.");
            return Ok(1603);
        }
        for (pid, path) in found {
            if stop_process(pid, &path).is_err() {
                message(session, 0x01000000, &format!(
                    "Could not close Chief of Staff (PID {pid}). Close the app, then run setup again."
                ));
                return Ok(1603);
            }
        }
    }
    if running(&root, &local, false)?.is_empty()
        && (previous.is_empty() || running(&previous, &local, false)?.is_empty())
    {
        Ok(0)
    } else {
        Err(())
    }
}
#[no_mangle]
pub extern "system" fn CosPreflight(session: u32) -> u32 {
    match std::panic::catch_unwind(|| preflight(session)) {
        Ok(Ok(code)) => code,
        _ => {
            message(session, 0x01000000, "Could not validate the Chief of Staff installation folder. Setup has stopped before making installation changes.");
            1603
        }
    }
}
#[no_mangle]
pub extern "system" fn CosCloseApplication(session: u32) -> u32 {
    match std::panic::catch_unwind(|| close_application(session)) {
        Ok(Ok(code)) => code,
        _ => {
            message(
                session,
                0x01000000,
                "Could not close Chief of Staff. Close the app, then run setup again.",
            );
            1603
        }
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn selects_only_the_default_preview_migration() {
        let local = r"C:\Users\me\AppData\Local";
        let preview = format!(r"{local}\Chief of Staff - PREVIEW");
        let canonical = format!(r"{local}\Chief of Staff");
        assert_eq!(
            select_layout(local, &preview, &preview, ""),
            (canonical.clone(), "2")
        );
        assert_eq!(
            select_layout(local, &canonical, &canonical, "2"),
            (canonical.clone(), "2")
        );
        assert_eq!(
            select_layout(local, &preview, &preview, "2"),
            (preview.clone(), "2")
        );
        assert_eq!(select_layout(local, "", "", ""), (canonical.clone(), "2"));
        assert_eq!(
            select_layout(local, r"D:\custom", r"D:\custom", ""),
            (r"D:\custom".into(), "1")
        );
        assert_eq!(
            select_layout(local, r"D:\custom", r"D:\custom", "2"),
            (r"D:\custom".into(), "2")
        );
        assert!(preview_migration(
            &preview.to_uppercase(),
            &canonical,
            local
        ));
        assert!(!preview_migration(
            r"D:\Chief of Staff - PREVIEW",
            &canonical,
            local
        ));
        assert!(!preview_migration(&preview, r"D:\custom", local));
    }
    #[test]
    #[ignore]
    fn held_process() {
        std::thread::sleep(std::time::Duration::from_secs(30));
    }
    #[test]
    fn stops_a_real_process_only_when_its_image_still_matches() {
        let root = std::env::temp_dir().join(format!("cos-preflight-test-{}", std::process::id()));
        let backend = root.join("backend");
        std::fs::create_dir_all(&backend).unwrap();
        let exe = backend.join("cosw.exe");
        std::fs::copy(std::env::current_exe().unwrap(), &exe).unwrap();
        let mut child = std::process::Command::new(&exe)
            .args(["--exact", "tests::held_process", "--ignored"])
            .stdout(std::process::Stdio::null())
            .spawn()
            .unwrap();
        let detected = running(root.to_str().unwrap(), r"Z:\nonexistent-profile", false).unwrap();
        stop_process(child.id(), r"Z:\some-other-process.exe").unwrap();
        assert!(child.try_wait().unwrap().is_none());
        stop_process(child.id(), exe.to_str().unwrap()).unwrap();
        child.wait().unwrap();
        stop_process(child.id(), exe.to_str().unwrap()).unwrap();
        let cleared = running(root.to_str().unwrap(), r"Z:\nonexistent-profile", false).unwrap();
        std::fs::remove_file(exe).unwrap();
        std::fs::remove_dir(backend).unwrap();
        std::fs::remove_dir(root).unwrap();
        assert!(detected.iter().any(|(_, path)| path.contains("cosw.exe")));
        assert!(cleared.is_empty());
    }
    #[test]
    fn detects_only_installed_and_legacy_paths() {
        let root = r"C:\Users\me\App\Chief of Staff";
        let local = r"C:\Users\me\App";
        for path in [
            format!(r"{root}\desktop.exe"),
            format!(r"{root}\BACKEND\cosw.exe"),
            format!(r"{local}\ChiefOfStaff\runtime\Scripts\cos.exe"),
        ] {
            assert!(owned(&path, root, local));
        }
        for path in [
            r"C:\other\cosw.exe",
            r"C:\repo\desktop.exe",
            r"C:\Users\me\App\Chief of Staff2\backend\cos.exe",
        ] {
            assert!(!owned(path, root, local));
        }
    }
    #[test]
    fn can_enumerate_without_changing_processes() {
        assert!(
            running(r"Z:\nonexistent-app", r"Z:\nonexistent-profile", false)
                .unwrap()
                .is_empty()
        );
    }
}
