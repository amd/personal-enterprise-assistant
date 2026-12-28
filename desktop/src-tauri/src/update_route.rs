// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//! Select the installed distribution's signed update repository. The public
//! updater key stays in the shell. A deployment profile can never replace it.
//!
//! Only the Windows installer registers a distribution, so elsewhere the route
//! code is exercised by its tests alone.
#![cfg_attr(not(windows), allow(dead_code, unused_imports))]

use base64::prelude::*;
use minisign_verify::{PublicKey, Signature};
use std::io::{ErrorKind, Read};
use std::path::PathBuf;

const FIELD: &str = "COS_SIGNED_UPDATE_REPOSITORY";
const DOMAIN: &str = "chief-of-staff/update-repository/v1\n";
const MAX_PROFILE: u64 = 64 * 1024;

fn decode_text(encoded: &str) -> Result<String, &'static str> {
    String::from_utf8(
        BASE64_STANDARD
            .decode(encoded)
            .map_err(|_| "bad encoding")?,
    )
    .map_err(|_| "bad text")
}

fn route(profile: &str, packaged_key: &str, pilot: bool) -> Result<String, &'static str> {
    let mut values = profile.lines().filter_map(|line| {
        let (name, value) = line.split_once('=')?;
        (name.trim() == FIELD).then_some(value.trim())
    });
    let value = values.next().ok_or("missing signed update repository")?;
    if values.next().is_some() {
        return Err("duplicate update repository");
    }
    let (content, sig) = value
        .split_once('.')
        .ok_or("incomplete update repository")?;
    let message = decode_text(content)?;
    let key = PublicKey::decode(&decode_text(packaged_key)?).map_err(|_| "bad packaged key")?;
    let signature = Signature::decode(&decode_text(sig)?).map_err(|_| "bad signature")?;
    key.verify(message.as_bytes(), &signature, false)
        .map_err(|_| "untrusted update repository")?;

    let repo = message.strip_prefix(DOMAIN).ok_or("wrong policy type")?;
    let url = tauri::Url::parse(repo).map_err(|_| "bad repository URL")?;
    if url.scheme() != "https"
        || url.host().is_none()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.query().is_some()
        || url.fragment().is_some()
        || url.as_str() != repo
        || repo.ends_with('/')
    {
        return Err("expected a credential-free HTTPS repository URL");
    }
    let release = if pilot {
        "download/beta-channel"
    } else {
        "latest/download"
    };
    Ok(format!("{repo}/releases/{release}/latest.json"))
}

#[cfg(windows)]
fn requires_profile() -> Result<bool, &'static str> {
    use winreg::enums::{HKEY_CURRENT_USER, KEY_READ, KEY_WOW64_64KEY};
    use winreg::RegKey;

    // This DWORD is the wrapped MSI's component key path, removed on uninstall.
    let key = match RegKey::predef(HKEY_CURRENT_USER).open_subkey_with_flags(
        r"Software\AMD\ChiefOfStaff\Installer",
        KEY_READ | KEY_WOW64_64KEY,
    ) {
        Ok(key) => key,
        Err(err) if err.kind() == ErrorKind::NotFound => return Ok(false),
        Err(_) => return Err("cannot read installer registration"),
    };
    match key.get_value::<u32, _>("DeploymentProfile") {
        Ok(1) => Ok(true),
        Err(err) if err.kind() == ErrorKind::NotFound => Ok(false),
        _ => Err("invalid deployment profile registration"),
    }
}

fn installed_profile() -> Result<String, &'static str> {
    let dir = std::env::var_os("LOCALAPPDATA").ok_or("missing local application data")?;
    let path = PathBuf::from(dir)
        .join("ChiefOfStaff")
        .join("deployment.env");
    let file = match std::fs::File::open(path) {
        Ok(file) => file,
        Err(err) if err.kind() == ErrorKind::NotFound => return Ok(String::new()),
        Err(_) => return Err("cannot open deployment profile"),
    };
    let mut contents = String::new();
    file.take(MAX_PROFILE + 1)
        .read_to_string(&mut contents)
        .map_err(|_| "cannot read deployment profile")?;
    if contents.len() as u64 > MAX_PROFILE {
        return Err("deployment profile too large");
    }
    Ok(contents)
}

pub fn is_upgrade(installed: &semver::Version, offered: &semver::Version) -> bool {
    offered > installed && (!installed.pre.is_empty() || offered.pre.is_empty())
}

fn releases_page(endpoint: &str) -> Option<String> {
    let url = tauri::Url::parse(endpoint).ok()?;
    if url.scheme() != "https" || !url.username().is_empty() || url.password().is_some() {
        return None;
    }
    [
        "/latest/download/latest.json",
        "/download/beta-channel/latest.json",
    ]
    .iter()
    .find_map(|suffix| endpoint.strip_suffix(suffix))
    .filter(|page| page.ends_with("/releases"))
    .map(str::to_owned)
}

#[tauri::command]
pub fn update_releases_page(app: tauri::AppHandle) -> Option<String> {
    let config = app.config().plugins.0.get("updater")?;
    releases_page(config.get("endpoints")?.get(0)?.as_str()?)
}

#[cfg(windows)]
pub fn configure<R: tauri::Runtime>(context: &mut tauri::Context<R>) {
    let pilot = !context.package_info().version.pre.is_empty();
    let Some(updater) = context.config_mut().plugins.0.get_mut("updater") else {
        return;
    };
    let selected = requires_profile().and_then(|required| {
        if !required {
            return Ok(None);
        }
        let profile = installed_profile()?;
        let endpoint = route(
            &profile,
            updater["pubkey"].as_str().unwrap_or_default(),
            pilot,
        )?;
        Ok(Some(endpoint))
    });
    match selected {
        Ok(Some(url)) => {
            updater["endpoints"] = serde_json::json!([url]);
            updater["requireSignedVersion"] = serde_json::json!(true);
        }
        Ok(None) => {} // Generic MSI uses its baked-in release configuration.
        Err(reason) => {
            // Empty endpoints fail a check without contacting a fallback host.
            updater["endpoints"] = serde_json::json!([]);
            crate::diagnostics::record(
                "updater.profile_rejected",
                serde_json::json!({"reason":reason}),
            );
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    // Disposable Tauri signer fixture. Only the public key and detached signature are retained.
    const KEY: &str = "dW50cnVzdGVkIGNvbW1lbnQ6IG1pbmlzaWduIHB1YmxpYyBrZXk6IDdEOTNGMzg1NUU2RkZDNjcKUldSbi9HOWVoZk9UZlF4UmI5U3ZvS0M3VXIzcTJiaHNtSTY3c09CTklzbW9scDh2YjVUdWc0c2kK";
    const PAYLOAD: &str =
        "Y2hpZWYtb2Ytc3RhZmYvdXBkYXRlLXJlcG9zaXRvcnkvdjEKaHR0cHM6Ly9leGFtcGxlLnRlc3Qvb3JnL2FwcA==";
    const SIGNATURE: &str = "dW50cnVzdGVkIGNvbW1lbnQ6IHNpZ25hdHVyZSBmcm9tIHRhdXJpIHNlY3JldCBrZXkKUlVSbi9HOWVoZk9UZlJGSTVxQWlXZnpxMFRERGluR2htcldMOWc1WkZ1ZFRndlFPQnBQVGJ3d0ZzYWxkd3ZNWTZTU2J6TFg4YkxuM25rUXVCZUlSOGUxZTFKVDdqTW5oeUF3PQp0cnVzdGVkIGNvbW1lbnQ6IHRpbWVzdGFtcDoxNzk2Njc2MjIzCWZpbGU6cm91dGUKN0MrZUxHTTVyYVZ0V29KRXlNNnk5UWp1SlhkU2NUaGUvN25STlBQQWJaRzVBYkxidG5mUVI1ZU5RM0NyZkxZV1VuY05TQjZpRmpWQ0lEMS9vWFpxQmc9PQo=";

    #[test]
    fn stable_rejects_prereleases_and_pilot_can_graduate_to_a_higher_stable() {
        let v = |version| semver::Version::parse(version).unwrap();
        assert!(!is_upgrade(&v("0.3.0"), &v("0.4.0-beta.1")));
        assert!(!is_upgrade(&v("0.3.0"), &v("0.3.0")));
        assert!(is_upgrade(&v("0.3.0"), &v("0.3.1")));
        assert!(is_upgrade(&v("0.3.1-beta.1"), &v("0.3.1-beta.2")));
        assert!(!is_upgrade(&v("0.3.1-beta.2"), &v("0.3.1-beta.1")));
        assert!(is_upgrade(&v("0.3.1-beta.2"), &v("0.3.1")));
    }

    #[test]
    fn recovery_page_follows_the_selected_feed() {
        let root = "https://example.test/org/app/releases";
        for channel in ["latest/download", "download/beta-channel"] {
            assert_eq!(
                releases_page(&format!("{root}/{channel}/latest.json")).as_deref(),
                Some(root)
            );
        }
        assert_eq!(
            releases_page("https://user@example.test/app/releases/latest/download/latest.json"),
            None
        );
        assert_eq!(releases_page(""), None);
    }

    #[test]
    fn selects_the_signed_repository_for_each_channel() {
        let profile = format!("EXAMPLE=unchanged\n{FIELD}={PAYLOAD}.{SIGNATURE}\n");
        for (pilot, channel) in [(true, "download/beta-channel"), (false, "latest/download")] {
            let expected = format!("https://example.test/org/app/releases/{channel}/latest.json");
            assert_eq!(route(&profile, KEY, pilot).unwrap(), expected);
        }
    }

    #[test]
    fn profile_cannot_choose_a_key_or_an_unsigned_url() {
        assert!(route("", KEY, false).is_err());
        assert!(route("COS_UPDATER_URL=https://example.test", KEY, false).is_err());
        let tampered = BASE64_STANDARD.encode(format!("{DOMAIN}https://other.test/org/app"));
        assert!(route(&format!("{FIELD}={tampered}.{SIGNATURE}"), KEY, false).is_err());
        let valid = format!("{FIELD}={PAYLOAD}.{SIGNATURE}");
        assert!(route(&valid, "untrusted-key", false).is_err());
        assert!(route(&format!("{valid}\n{valid}"), KEY, false).is_err());
        assert!(route(&format!("{FIELD}="), KEY, false).is_err());
    }
}
