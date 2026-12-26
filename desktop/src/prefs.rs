//! Settings the app's own browser profile gets before the browser starts (the user's normal browser is not touched):
//! downloads over plain http are not held back, and on Linux Chromium's GTK look, so that the window has the desktop's own
//! title bar (GNOME).
use std::fs::{self, OpenOptions};
use std::io::{ErrorKind, Write};
#[cfg(unix)]
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;

use serde_json::{Map, Value, json};

#[cfg(unix)]
use crate::paths;

/// Next to browser.txt: the profile that has been given the look. It is done once, so that a theme picked later stays.
#[cfg(unix)]
const DONE: &str = "gtk-look";

/// Call before the browser starts. A failure is never a reason not to start: it is simply tried again the next time.
pub fn apply(profile: &Path) {
    // a running browser would write its own settings over ours when it ends
    if in_use(profile) {
        return;
    }
    let preferences = profile.join("Default/Preferences");
    #[cfg(unix)]
    {
        let Ok(base) = paths::base() else { return };
        let marker = base.join(DONE);
        let done = fs::read(&marker).is_ok_and(|p| p == profile.as_os_str().as_encoded_bytes());
        // (a profile that was deleted is new again)
        let gtk = !done || !preferences.exists();
        if set(&preferences, gtk).is_some() && gtk {
            let _ = fs::write(marker, profile.as_os_str().as_encoded_bytes());
        }
    }
    #[cfg(windows)]
    set(&preferences, false);
}

#[cfg(unix)]
fn in_use(profile: &Path) -> bool {
    fs::symlink_metadata(profile.join("SingletonLock")).is_ok()
}

/// The browser holds "lockfile" open, so that it cannot be removed; one left over from a crash can.
#[cfg(windows)]
fn in_use(profile: &Path) -> bool {
    fs::remove_file(profile.join("lockfile")).is_err_and(|e| e.kind() != ErrorKind::NotFound)
}

/// Changes the settings and keeps everything else; the file is only written if that changes something.
/// None: the file is left as it was.
fn set(file: &Path, gtk: bool) -> Option<()> {
    let before: Option<Value> = match fs::read(file) {
        Ok(text) => Some(serde_json::from_slice(&text).ok()?),
        Err(e) if e.kind() == ErrorKind::NotFound => None,
        Err(_) => return None,
    };
    let mut all = before.clone().unwrap_or_else(|| Value::Object(Map::new()));
    // Clad is served over plain http: without this, every download waits for "keep?". A value already there stays.
    let mut at = &mut all;
    for name in ["profile", "content_settings", "exceptions", "mixed_script"] {
        at = object(at, name)?;
    }
    at.as_object_mut()?
        .entry("http://*,*")
        .or_insert_with(|| json!({"setting": 1}));
    if gtk {
        object(object(&mut all, "extensions")?, "theme")?
            .as_object_mut()?
            .insert("system_theme".into(), 1.into()); // 1 = GTK
        object(&mut all, "browser")?
            .as_object_mut()?
            .insert("custom_chrome_frame".into(), true.into());
    }
    if before.as_ref() == Some(&all) {
        return Some(());
    }
    fs::create_dir_all(file.parent()?).ok()?;
    let temp = file.with_extension(format!("clad-{}", std::process::id()));
    let mut options = OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    options.mode(0o600);
    let written = options
        .open(&temp)
        .and_then(|mut f| {
            f.write_all(&serde_json::to_vec(&all)?)?;
            f.sync_all()
        })
        .and_then(|()| fs::rename(&temp, file));
    if written.is_err() {
        let _ = fs::remove_file(&temp);
    }
    written.ok()
}

/// The object `parent[name]`, made if it is missing. None if something else is there.
fn object<'a>(parent: &'a mut Value, name: &str) -> Option<&'a mut Value> {
    let child = parent
        .as_object_mut()?
        .entry(name)
        .or_insert_with(|| Value::Object(Map::new()));
    child.is_object().then_some(child)
}
