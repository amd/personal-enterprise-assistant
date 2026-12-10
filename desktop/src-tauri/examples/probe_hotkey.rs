// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//! Does the dictation hotkey actually bind, and does it fire?
//!
//! Spec §9 defaults to the bare right Alt key and falls back to `Alt+Space`
//! only if `AltRight` "proves unregisterable" -- shipping a default that
//! silently does not bind being the one outcome that clause exists to
//! prevent. Both halves of that turned out to be wrong here, and neither was
//! discoverable by reading alone, which is why this file is committed.
//!
//! Three separate findings, in the order they have to be understood:
//!
//! 1. **`global-hotkey 0.8.0` cannot express `AltRight` at all.** Its
//!    `key_to_vk` table (`platform_impl/windows/mod.rs:204`) has no arm for
//!    `Code::AltRight`, so `register()` returns `FailedToRegister("Unknown
//!    VKCode for AltRight")` before Win32 is ever asked. That is a crate
//!    limit, not an OS one -- hence this probe calling `RegisterHotKey`
//!    directly, so the claim being made about Windows is measured about
//!    Windows.
//!
//! 2. **Win32 accepts a bare `VK_RMENU` registration and then never fires
//!    it.** `RegisterHotKey(NULL, id, 0, VK_RMENU)` returns success; an
//!    injected right-Alt press produces no `WM_HOTKEY`. Right Alt *is* the
//!    Alt modifier, so pressing it sets the modifier state the registration
//!    asked to be empty, and nothing matches. A return code is therefore not
//!    evidence that a hotkey works, which is why every candidate below is
//!    pressed as well as registered.
//!
//! 3. **`Alt+Space` is already taken on this machine** -- `0x80070581
//!    ERROR_HOTKEY_ALREADY_REGISTERED`, i.e. another running process owns it.
//!    The spec's documented fallback is unavailable here.
//!
//! So the probe measures a candidate set rather than a single choice. Run:
//! `cargo run --example probe_hotkey --manifest-path desktop/src-tauri/Cargo.toml`

#[cfg(not(windows))]
fn main() {
    eprintln!("Windows only.");
}

#[cfg(windows)]
fn main() {
    use windows::Win32::UI::Input::KeyboardAndMouse::{
        HOT_KEY_MODIFIERS, INPUT, INPUT_0, INPUT_KEYBOARD, KEYBDINPUT, KEYEVENTF_KEYUP, MOD_ALT,
        MOD_CONTROL, MOD_NOREPEAT, MOD_SHIFT, RegisterHotKey, SendInput, UnregisterHotKey,
        VIRTUAL_KEY, VK_CONTROL, VK_D, VK_F9, VK_MENU, VK_Q, VK_RMENU, VK_SHIFT, VK_SPACE,
    };
    use windows::Win32::UI::WindowsAndMessaging::{MSG, PM_REMOVE, PeekMessageW, WM_HOTKEY};

    fn key(vk: VIRTUAL_KEY, up: bool) -> INPUT {
        INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT {
                    wVk: vk,
                    wScan: 0,
                    dwFlags: if up {
                        KEYEVENTF_KEYUP
                    } else {
                        Default::default()
                    },
                    time: 0,
                    dwExtraInfo: 0,
                },
            },
        }
    }

    // WM_HOTKEY is posted to this thread's queue, not to a window, because
    // every registration here passes a null HWND.
    fn pump_for(id: i32) -> bool {
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(1);
        while std::time::Instant::now() < deadline {
            let mut msg = MSG::default();
            while unsafe { PeekMessageW(&mut msg, None, 0, 0, PM_REMOVE) }.as_bool() {
                if msg.message == WM_HOTKEY && msg.wParam.0 as i32 == id {
                    return true;
                }
            }
            std::thread::sleep(std::time::Duration::from_millis(20));
        }
        false
    }

    // (accelerator as the config would spell it, Win32 modifiers, key, the
    // modifier keys to hold while injecting)
    let candidates: [(&str, HOT_KEY_MODIFIERS, VIRTUAL_KEY, &[VIRTUAL_KEY]); 6] = [
        ("AltRight (bare)", MOD_NOREPEAT, VK_RMENU, &[]),
        ("Alt+Space", MOD_ALT | MOD_NOREPEAT, VK_SPACE, &[VK_MENU]),
        (
            "Ctrl+Shift+Space",
            MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT,
            VK_SPACE,
            &[VK_CONTROL, VK_SHIFT],
        ),
        (
            "Ctrl+Alt+D",
            MOD_CONTROL | MOD_ALT | MOD_NOREPEAT,
            VK_D,
            &[VK_CONTROL, VK_MENU],
        ),
        ("Alt+Q", MOD_ALT | MOD_NOREPEAT, VK_Q, &[VK_MENU]),
        ("F9 (bare)", MOD_NOREPEAT, VK_F9, &[]),
    ];

    for (id, (label, mods, vk, holds)) in candidates.iter().enumerate() {
        let id = id as i32 + 1;
        match unsafe { RegisterHotKey(None, id, *mods, vk.0 as u32) } {
            Err(e) => println!("{label:<18} register FAILED -- {e}"),
            Ok(()) => {
                let mut presses: Vec<INPUT> = holds.iter().map(|k| key(*k, false)).collect();
                presses.push(key(*vk, false));
                presses.push(key(*vk, true));
                presses.extend(holds.iter().rev().map(|k| key(*k, true)));
                unsafe { SendInput(&presses, std::mem::size_of::<INPUT>() as i32) };
                let fired = pump_for(id);
                println!(
                    "{label:<18} registered, and an injected press {}",
                    if fired {
                        "FIRED"
                    } else {
                        "produced NO WM_HOTKEY"
                    }
                );
                unsafe { UnregisterHotKey(None, id) }.ok();
            }
        }
    }
}
