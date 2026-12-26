//! Settings the app's own browser profile gets before the browser starts (the user's normal browser is not touched):
//! downloads over plain http are not held back and nothing is asked about them, and on Linux Chromium's GTK look, so that
//! the window has the desktop's own title bar (GNOME).
use std::fs::{self, OpenOptions};
use std::io::{ErrorKind, Write};
#[cfg(unix)]
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;

use serde_json::{Map, Value, json};

#[cfg(unix)]
use crate::{paths, popup, ui};

/// Next to browser.txt: the profile that has been given the look. It is done once, so that a theme picked later stays.
#[cfg(unix)]
const DONE: &str = "gtk-look";
/// Next to it: when the user was last asked to start Clad again.
#[cfg(unix)]
const TOLD: &str = "told-restart";
/// Where the download setting is in the file.
#[cfg(unix)]
const ALLOWED: &str = "/profile/content_settings/exceptions/mixed_script/http:~1~1*,*";

/// Call before the browser starts. A failure is never a reason not to start: it is simply tried again the next time.
pub fn apply(profile: &Path) {
    let preferences = profile.join("Default/Preferences");
    // a running browser would write its own settings over ours when it ends
    if in_use(profile) {
        #[cfg(unix)]
        ask_for_restart(&preferences);
        return;
    }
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

/// The browser's lock stays behind after a crash or a shutdown, so a process with this profile must be there too. The pid in
/// the lock is no help: a Flatpak or Snap browser counts its own.
#[cfg(unix)]
fn in_use(profile: &Path) -> bool {
    if fs::symlink_metadata(profile.join("SingletonLock")).is_err() {
        return false;
    }
    let Ok(processes) = fs::read_dir("/proc") else {
        return true;
    };
    let mut wanted = b"--user-data-dir=".to_vec();
    wanted.extend_from_slice(profile.as_os_str().as_encoded_bytes());
    processes
        .flatten()
        .any(|p| fs::read(p.path().join("cmdline")).is_ok_and(|c| has_argument(&c, &wanted)))
}

/// Arguments end with a NUL; Chromium's processes may have them all in one, with spaces between.
#[cfg(unix)]
fn has_argument(cmdline: &[u8], wanted: &[u8]) -> bool {
    cmdline.split(|&b| b == 0).any(|part| {
        part.windows(wanted.len()).enumerate().any(|(at, found)| {
            let rest = &part[at + wanted.len()..];
            found == wanted && (at == 0 || part[at - 1] == b' ') && (rest.is_empty() || rest.starts_with(b" --"))
        })
    })
}

/// The running browser does not have the download setting and it cannot be written now: say what helps, once a day.
#[cfg(unix)]
fn ask_for_restart(preferences: &Path) {
    let missing = match fs::read(preferences) {
        Ok(text) => serde_json::from_slice::<Value>(&text).is_ok_and(|all| all.pointer(ALLOWED).is_none()),
        Err(e) => e.kind() == ErrorKind::NotFound,
    };
    let Ok(base) = paths::base() else { return };
    let told = base.join(TOLD);
    if missing && !popup::within(&told, popup::DAY) && fs::write(told, popup::now().to_string()).is_ok() {
        ui::notify("Close all Clad windows once and open Clad again, then downloads are saved without a question.");
    }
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
    // The second one: several downloads after one click (a set of parts) are not stopped either.
    let mut at = &mut all;
    for name in ["profile", "content_settings", "exceptions"] {
        at = object(at, name)?;
    }
    for name in ["mixed_script", "automatic_downloads"] {
        object(at, name)?
            .as_object_mut()?
            .entry("http://*,*")
            .or_insert_with(|| json!({"setting": 1}));
    }
    // no "where to save?" dialog
    object(&mut all, "download")?
        .as_object_mut()?
        .entry("prompt_for_download")
        .or_insert(false.into());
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
