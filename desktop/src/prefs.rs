//! Settings the app's own browser profile gets before the browser starts (the user's normal browser is not touched):
//! downloads over plain http are not held back and nothing is asked about them, and on Linux Chromium's GTK look, so that
//! the window has the desktop's own title bar (GNOME). The update window's profile gets the same, new each time.
//! Clad's own address may also open this app's clad-desktop: links (the Settings page's server list) and, on Linux, Bambu Studio
//! (bambustudio:) without the browser asking each time.
//! And none of the browser's own popups and bars show in Clad's window (contract 52): passwords, autofill, translate,
//! restore after a crash, the download bubble, permission questions.
use std::fs::{self, OpenOptions};
use std::io::{ErrorKind, Write};
#[cfg(unix)]
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;

/// The profile of the app's window.
pub const WEB: &str = "profile";
/// The update window's profile, next to "profile".
pub const POPUP: &str = "popup-profile";

use serde_json::{Map, Value, json};

use crate::servers::Servers;
use crate::{SCHEME, paths};

#[cfg(unix)]
use crate::{popup, ui};

/// Next to browser.txt: the profile that has been given the look, and a second line "system" if that is the look with the
/// system's title bar. It is done once (and again when the look changes), so that a choice made later stays.
#[cfg(unix)]
const DONE: &str = "gtk-look";
/// Apps before 1.1.2 kept a second profile for the chooser and local mode, next to "profile".
pub const LOCAL: &str = "local-profile";
/// Next to it: when the user was last asked to start Clad again.
#[cfg(unix)]
const TOLD: &str = "told-restart";
/// Where the download setting is in the file.
#[cfg(unix)]
const ALLOWED: &str = "/profile/content_settings/exceptions/mixed_script/http:~1~1*,*";

/// Permissions that no page of Clad uses.
const BLOCKED: [&str; 13] = [
    "notifications",
    "geolocation",
    "media_stream_camera",
    "media_stream_mic",
    "midi_sysex",
    "usb_guard",
    "serial_guard",
    "hid_guard",
    "bluetooth_guard",
    "bluetooth_scanning",
    "window_placement",
    "local_fonts",
    "idle_detection",
];

/// Call before the browser starts. A failure is never a reason not to start: it is simply tried again the next time.
pub fn apply(profile: &Path, system_frame: bool) {
    // every saved server, and those the profile has been to
    let mut clad = visited(profile);
    let saved = paths::base().ok().and_then(|base| Servers::load(&base));
    for server in saved.unwrap_or_default().list {
        if !clad.contains(&server.url) {
            clad.push(server.url);
        }
    }
    // this computer's own Clad: any port, it changes with every start and is not known before the browser is started
    let own = "http://127.0.0.1".to_string();
    if crate::shell::LOCAL && !clad.contains(&own) {
        clad.push(own);
    }
    // (an old second profile goes once nothing runs in it)
    if let Some(old) = profile.parent().map(|d| d.join(LOCAL)).filter(|old| !in_use(old)) {
        let _ = fs::remove_dir_all(old);
    }
    #[cfg(unix)]
    apply_noting(profile, system_frame, DONE, &clad);
    #[cfg(windows)]
    apply_noting(profile, system_frame, "", &clad);
    // the browser ends with its last window: the launcher stops then, and a local server with it
    keep_no_background(profile);
}

/// The addresses of the Clad servers this profile has been to: connect.html goes to `<origin>/?app=1`, and the browser's
/// history has that. (The address itself is in the page's storage, which only the browser can read.)
fn visited(profile: &Path) -> Vec<String> {
    const MARK: &[u8] = b"/?app=1";
    let mut found = Vec::new();
    // the newest entries are in the second file until the browser folds it into the first
    for name in ["Default/History", "Default/History-wal"] {
        let file = profile.join(name);
        if !fs::metadata(&file).is_ok_and(|m| m.len() < 64 << 20) {
            continue;
        }
        let Ok(bytes) = fs::read(file) else { continue };
        for end in places(&bytes, MARK) {
            // back over the host and port to the "//", then over the scheme
            let host = |b: u8| b.is_ascii_alphanumeric() || b".-:[]_".contains(&b);
            let start = bytes[..end].iter().rposition(|&b| !host(b)).unwrap_or(0);
            let Some(authority) = bytes.get(start + 1..end).filter(|a| !a.is_empty()) else {
                continue;
            };
            let before = &bytes[..start + 1];
            let scheme = ["https://", "http://"]
                .into_iter()
                .find(|s| before.ends_with(s.as_bytes()));
            if let Some(scheme) = scheme {
                let origin = format!("{scheme}{}", String::from_utf8_lossy(authority));
                if !found.contains(&origin) {
                    found.push(origin);
                }
            }
        }
    }
    found.sort();
    found
}

fn keep_no_background(profile: &Path) {
    if in_use(profile) {
        return;
    }
    let file = profile.join("Local State");
    let mut all: Value = match fs::read(&file) {
        Ok(text) => match serde_json::from_slice(&text) {
            Ok(all) => all,
            Err(_) => return,
        },
        Err(e) if e.kind() == ErrorKind::NotFound => Value::Object(Map::new()),
        Err(_) => return,
    };
    let before = all.clone();
    let _ = local_state(&mut all);
    if all != before {
        let _ = write(&file, &all);
    }
}

/// The settings that are the whole browser's ("Local State").
fn local_state(all: &mut Value) -> Option<()> {
    put(all, "background_mode", "enabled", false)?;
    // Brave's bar about its usage statistics: not shown, and nothing is sent without it having been seen
    let p3a = object(object(all, "brave")?, "p3a")?.as_object_mut()?;
    if p3a.get("notice_acknowledged") != Some(&true.into()) {
        p3a.insert("notice_acknowledged".into(), true.into());
        p3a.insert("enabled".into(), false.into());
    }
    Some(())
}

/// `all[group][name] = value`.
fn put(all: &mut Value, group: &str, name: &str, value: impl Into<Value>) -> Option<()> {
    object(all, group)?.as_object_mut()?.insert(name.into(), value.into());
    Some(())
}

/// No popup or bar of the browser's own over Clad's window.
fn quiet(all: &mut Value, clad: &[String]) -> Option<()> {
    for (group, name) in [
        // "Save password?", "Change your password", autofill of addresses and cards
        ("profile", "password_manager_enabled"),
        ("profile", "password_manager_leak_detection"),
        ("autofill", "profile_enabled"),
        ("autofill", "credit_card_enabled"),
        ("translate", "enabled"),
        // the list that opens by itself when a download finishes (the page says that one started)
        ("download_bubble", "partial_view_enabled"),
        ("signin", "allowed_on_next_startup"),
        // "open these links with this site?"
        ("custom_handlers", "enabled"),
    ] {
        put(all, group, name, false)?;
    }
    let map = all.as_object_mut()?;
    map.insert("credentials_enable_service".into(), false.into());
    map.insert("credentials_enable_autosignin".into(), false.into());
    // ended cleanly, so no "Restore pages?" after a crash or a kill
    put(all, "profile", "exit_type", "Normal")?;
    put(all, "profile", "exited_cleanly", true)?;
    // questions for permissions Clad does not use are answered with no (2 = block)
    let defaults = object(object(all, "profile")?, "default_content_setting_values")?.as_object_mut()?;
    for name in BLOCKED {
        defaults.insert(name.into(), 2.into());
    }
    // copying and pasting in Clad's own pages never asks (1 = allow)
    for origin in clad {
        let clipboard = object(
            object(object(object(all, "profile")?, "content_settings")?, "exceptions")?,
            "clipboard",
        )?;
        put(clipboard, &format!("{origin},*"), "setting", 1)?;
    }
    Some(())
}

fn apply_noting(profile: &Path, system_frame: bool, done: &str, clad: &[String]) {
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
        let marker = base.join(done);
        let normal = profile.as_os_str().as_encoded_bytes();
        let system = [normal, b"\nsystem"].concat();
        let before = fs::read(&marker).unwrap_or_default();
        // (a profile that was deleted is new again)
        let new = (before != normal && before != system) || !preferences.exists();
        let changed = new || (before == system) != system_frame;
        if set(&preferences, new, changed.then_some(!system_frame), clad).is_some() && changed {
            let _ = fs::write(marker, if system_frame { &system[..] } else { normal });
        }
    }
    #[cfg(windows)]
    {
        let _ = (system_frame, done);
        set(&preferences, false, None, clad);
    }
}

/// The update window's profile in `dir`, made new with the app profile's settings. A failure never stops the window.
pub fn fresh(dir: &Path, system_frame: bool) {
    let popup = dir.join(POPUP);
    // an earlier update window that is still open keeps its profile
    if in_use(&popup) {
        return;
    }
    // (a link is removed itself, never followed)
    let _ = fs::remove_dir_all(&popup);
    let gtk = cfg!(unix);
    set(
        &popup.join("Default/Preferences"),
        gtk,
        gtk.then_some(!system_frame),
        &[],
    );
    // a Brave notice that was answered in the app does not show again
    let state = fs::read(dir.join("profile/Local State"))
        .ok()
        .and_then(|text| serde_json::from_slice::<Value>(&text).ok());
    if let Some(p3a) = state
        .as_ref()
        .and_then(|s| s.pointer("/brave/p3a"))
        .filter(|v| v.is_object())
    {
        let _ = write(&popup.join("Local State"), &json!({"brave": {"p3a": p3a}}));
    }
}

/// Where `what` is in `bytes`.
#[cfg(windows)]
fn places<'a>(bytes: &'a [u8], what: &'a [u8]) -> impl Iterator<Item = usize> + 'a {
    let found = bytes.windows(what.len()).enumerate();
    found
        .filter(move |(_, w)| w[0] == what[0] && *w == what)
        .map(|(at, _)| at)
}

/// Where `what` is in `bytes` (memmem: this runs at every start, over a few megabytes).
#[cfg(unix)]
fn places<'a>(bytes: &'a [u8], what: &'a [u8]) -> impl Iterator<Item = usize> + 'a {
    let mut from = 0;
    std::iter::from_fn(move || {
        let rest = &bytes[from..];
        // SAFETY: both pointers come with their own lengths
        let found = unsafe { libc::memmem(rest.as_ptr().cast(), rest.len(), what.as_ptr().cast(), what.len()) };
        if found.is_null() {
            return None;
        }
        let at = from + (found as usize - rest.as_ptr() as usize);
        from = at + what.len();
        Some(at)
    })
}

/// The browser's lock stays behind after a crash or a shutdown, so a process with this profile must be there too. The pid in
/// the lock is no help: a Flatpak or Snap browser counts its own.
#[cfg(unix)]
pub fn in_use(profile: &Path) -> bool {
    if fs::symlink_metadata(profile.join("SingletonLock")).is_err() {
        return false;
    }
    processes(profile).is_none_or(|found| !found.is_empty())
}

/// (pid, command line) of every process with this profile; None if they cannot be listed.
#[cfg(unix)]
fn processes(profile: &Path) -> Option<Vec<(u32, Vec<u8>)>> {
    let all = fs::read_dir("/proc").ok()?;
    let mut wanted = b"--user-data-dir=".to_vec();
    wanted.extend_from_slice(profile.as_os_str().as_encoded_bytes());
    let found = all.flatten().filter_map(|p| {
        let pid = p.file_name().to_str()?.parse().ok()?;
        let cmdline = fs::read(p.path().join("cmdline")).ok()?;
        has_argument(&cmdline, &wanted).then_some((pid, cmdline))
    });
    Some(found.collect())
}

/// Closes the browser of one of the app's own profiles (it holds nothing but Clad's windows), and waits a moment until it
/// is gone. True if there was one.
#[cfg(target_os = "linux")]
pub fn end(profile: &Path) -> bool {
    // the browser itself, not its helpers, which have a --type: they end with it
    let browsers = || {
        let mut found = processes(profile).unwrap_or_default();
        found.retain(|(pid, c)| *pid != std::process::id() && !c.windows(7).any(|w| w == b"--type="));
        found
    };
    let found = browsers();
    for (pid, _) in &found {
        // SAFETY: a signal to a process that was just seen with our own profile
        unsafe { libc::kill(*pid as libc::pid_t, libc::SIGTERM) };
    }
    let start = std::time::Instant::now();
    while !browsers().is_empty() && start.elapsed() < std::time::Duration::from_secs(3) {
        std::thread::sleep(std::time::Duration::from_millis(50));
    }
    !found.is_empty()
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
pub fn in_use(profile: &Path) -> bool {
    fs::remove_file(profile.join("lockfile")).is_err_and(|e| e.kind() != ErrorKind::NotFound)
}

/// Changes the settings and keeps everything else; the file is only written if that changes something.
/// `gtk`: the GTK theme. `frame`: whether Chromium draws the title bar itself; None keeps what is there.
/// `clad`: addresses that may open Bambu Studio without a question.
/// None: the file is left as it was.
fn set(file: &Path, gtk: bool, frame: Option<bool>, clad: &[String]) -> Option<()> {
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
    }
    if let Some(custom) = frame {
        object(&mut all, "browser")?
            .as_object_mut()?
            .insert("custom_chrome_frame".into(), custom.into());
    }
    if !clad.is_empty() {
        allow_links(&mut all, clad)?;
    }
    quiet(&mut all, clad)?;
    if before.as_ref() == Some(&all) {
        return Some(());
    }
    write(file, &all)
}

/// Only these links, only for `clad`. Two settings of Chromium (chrome/browser/external_protocol/
/// external_protocol_handler.cc, GetBlockState):
/// - protocol_handler.allowed_origin_protocol_pairs {origin: {scheme: true}}, what "Always allow" writes. It is only read for
///   https and this computer's own addresses;
/// - protocol_handler.policy.auto_launch_protocols_from_origins [{protocol, allowed_origins}], where the policy
///   AutoLaunchProtocolsFromOrigins arrives. It is read for plain http too, which is how Clad is served in a home network.
fn allow_links(all: &mut Value, clad: &[String]) -> Option<()> {
    // (Bambu Studio also on Windows: the question would be a popup, contract 52)
    let schemes: &[&str] = &["bambustudio", SCHEME];
    let handler = object(all, "protocol_handler")?;
    let pairs = object(handler, "allowed_origin_protocol_pairs")?;
    for origin in clad {
        // (a pattern without a port is no origin)
        if origin != "http://127.0.0.1" {
            let allowed = object(pairs, origin)?.as_object_mut()?;
            for scheme in schemes {
                allowed.insert((*scheme).into(), true.into());
            }
        }
    }
    let list = object(handler, "policy")?
        .as_object_mut()?
        .entry("auto_launch_protocols_from_origins")
        .or_insert_with(|| json!([]))
        .as_array_mut()?;
    for scheme in schemes {
        let ours = json!({"protocol": scheme, "allowed_origins": clad});
        match list.iter_mut().find(|e| e["protocol"] == *scheme) {
            Some(entry) => *entry = ours,
            None => list.push(ours),
        }
    }
    Some(())
}

/// Replaces the file in one step, readable for this user only.
fn write(file: &Path, all: &Value) -> Option<()> {
    fs::create_dir_all(file.parent()?).ok()?;
    let temp = file.with_extension(format!("clad-{}", std::process::id()));
    let mut options = OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    options.mode(0o600);
    let written = options
        .open(&temp)
        .and_then(|mut f| {
            f.write_all(&serde_json::to_vec(all)?)?;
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

#[cfg(test)]
mod tests {
    use super::*;

    fn dir(name: &str) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!("clad-prefs-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn read(file: &Path) -> Value {
        serde_json::from_slice(&fs::read(file).unwrap()).unwrap()
    }

    fn assert_quiet(all: &Value) {
        for at in [
            "/credentials_enable_service",
            "/credentials_enable_autosignin",
            "/profile/password_manager_enabled",
            "/profile/password_manager_leak_detection",
            "/autofill/profile_enabled",
            "/autofill/credit_card_enabled",
            "/translate/enabled",
            "/download_bubble/partial_view_enabled",
            "/signin/allowed_on_next_startup",
            "/custom_handlers/enabled",
        ] {
            assert_eq!(all.pointer(at), Some(&false.into()), "{at}");
        }
        assert_eq!(all["profile"]["exit_type"], "Normal");
        assert_eq!(all["profile"]["exited_cleanly"], true);
        for name in BLOCKED {
            assert_eq!(all["profile"]["default_content_setting_values"][name], 2, "{name}");
        }
    }

    #[test]
    fn a_new_profile_is_quiet_and_may_use_the_clipboard_on_clad() {
        let dir = dir("new");
        let file = dir.join("Default/Preferences");
        let clad = ["http://192.168.1.20:8801".to_string()];
        assert!(set(&file, false, None, &clad).is_some());
        let all = read(&file);
        assert_quiet(&all);
        assert_eq!(
            all["profile"]["content_settings"]["exceptions"]["clipboard"],
            json!({"http://192.168.1.20:8801,*": {"setting": 1}})
        );
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn an_existing_profile_keeps_everything_else() {
        let dir = dir("old");
        let file = dir.join("Preferences");
        let before = json!({
            "credentials_enable_service": true,
            "translate": {"enabled": true, "other": 1},
            "profile": {"name": "x", "exit_type": "Crashed",
                "default_content_setting_values": {"notifications": 1, "images": 1},
                "content_settings": {"exceptions": {"clipboard": {"https://other.example,*": {"setting": 2}}}}},
        });
        fs::write(&file, before.to_string()).unwrap();
        assert!(set(&file, false, None, &["https://clad.example.org".to_string()]).is_some());
        let all = read(&file);
        assert_quiet(&all);
        assert_eq!(all["translate"]["other"], 1);
        assert_eq!(all["profile"]["name"], "x");
        assert_eq!(all["profile"]["default_content_setting_values"]["images"], 1);
        let clipboard = &all["profile"]["content_settings"]["exceptions"]["clipboard"];
        assert_eq!(clipboard["https://other.example,*"]["setting"], 2);
        assert_eq!(clipboard["https://clad.example.org,*"]["setting"], 1);
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn braves_statistics_bar_stays_away_and_an_answered_one_is_left() {
        let mut all = json!({});
        local_state(&mut all).unwrap();
        assert_eq!(
            all["brave"]["p3a"],
            json!({"enabled": false, "notice_acknowledged": true})
        );
        assert_eq!(all["background_mode"]["enabled"], false);
        let mut answered = json!({"brave": {"p3a": {"enabled": true, "notice_acknowledged": true}}});
        local_state(&mut answered).unwrap();
        assert_eq!(answered["brave"]["p3a"]["enabled"], true);
    }
}
