// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//! Text size, applied as a webview zoom on top of Windows' own "Text size".
//!
//! WebView2 already applies that Windows setting, as a zoom of the whole page
//! rather than text alone (Microsoft, WebView2Feedback#3699). So 100% here *is*
//! "match Windows", and anything else multiplies it.

#[tauri::command]
pub fn apply_text_scale(webview: tauri::Webview, percent: u32) -> Result<(), String> {
    webview
        .set_zoom(zoom_for(percent))
        .map_err(|e| format!("Could not set the window zoom: {e}"))
}

fn zoom_for(percent: u32) -> f64 {
    f64::from(percent.clamp(50, 300)) / 100.0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hundred_percent_leaves_windows_in_charge() {
        assert_eq!(zoom_for(100), 1.0);
        assert_eq!(zoom_for(125), 1.25);
    }

    #[test]
    fn absurd_values_are_clamped() {
        assert_eq!(zoom_for(0), 0.5);
        assert_eq!(zoom_for(10_000), 3.0);
    }
}
