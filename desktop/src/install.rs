//! Per user install and uninstall, without admin rights.
use std::fs;
use std::path::{Path, PathBuf};

#[cfg(unix)]
use crate::SCHEME;
use crate::browser::{self, Browser, Kind};
use crate::{app, chooser, paths, popup, prefs, version};

#[cfg(unix)]
const ICON: (&str, &[u8]) = ("clad.png", include_bytes!("../clad.png"));
#[cfg(windows)]
const ICON: (&str, &[u8]) = ("clad.ico", include_bytes!("../clad.ico"));
/// which browser is used, so that the profile (address and login) stays with it
const STATE: &str = "browser.txt";

fn fail(what: &str, path: &Path) -> impl FnOnce(std::io::Error) -> String {
    let message = format!("Cannot {what} {}", path.display());
    move |e| format!("{message}: {e}")
}

fn remembered(base: &Path) -> Option<(Browser, PathBuf)> {
    let text = fs::read_to_string(base.join(STATE)).ok()?;
    let mut lines = text.lines();
    let kind = Kind::parse(lines.next()?)?;
    let program = lines.next()?.to_string();
    Some((Browser { kind, program }, PathBuf::from(lines.next()?)))
}

/// The browser to use: the one of before while it exists, else the first one found. Remembers it.
pub fn browser() -> Result<Browser, String> {
    let base = paths::base()?;
    let before = remembered(&base);
    if let Some((b, _)) = before.as_ref().filter(|(b, _)| b.usable()) {
        return Ok(Browser {
            kind: b.kind,
            program: b.program.clone(),
        });
    }
    let found = browser::find().ok_or(if cfg!(windows) {
        "No Microsoft Edge, Google Chrome or Brave was found. Install one of them and try again. Nothing was changed."
    } else {
        "No Chrome, Chromium, Brave, Edge or Vivaldi was found. Install one of them (for example Chromium from your \
         software centre) and try again. Nothing was changed."
    })?;
    let data = found.dir()?;
    fs::create_dir_all(&base).map_err(fail("create", &base))?;
    fs::create_dir_all(&data).map_err(fail("create", &data))?;
    if let Some((_, old)) = before
        && old != data
        && old.file_name() == Some("clad-desktop".as_ref())
    {
        // the earlier browser is gone: take the saved address and login along
        if old.join("profile").is_dir() && !data.join("profile").exists() {
            let _ = fs::rename(old.join("profile"), data.join("profile"));
        }
        let _ = fs::remove_file(old.join("connect.html"));
        let _ = fs::remove_dir_all(old.join(prefs::POPUP));
        if old != base {
            let _ = fs::remove_dir_all(&old);
        }
    }
    let state = format!("{}\n{}\n{}\n", found.kind.name(), found.program, data.display());
    fs::write(base.join(STATE), state).map_err(fail("write in", &base))?;
    Ok(found)
}

/// Copies this program to its place and makes the shortcuts. Safe to run again.
pub fn install() -> Result<Browser, String> {
    let browser = browser()?; // first: without a browser nothing is changed
    let base = paths::base()?;
    let exe = paths::installed_exe()?;
    if !paths::running_installed() {
        copy_program(&exe)?;
    }
    let icon = base.join(ICON.0);
    fs::write(&icon, ICON.1).map_err(fail("write", &icon))?;
    shortcuts(&browser, &exe, &icon)?;
    Ok(browser)
}

fn copy_program(exe: &Path) -> Result<(), String> {
    let me = std::env::current_exe().map_err(|e| e.to_string())?;
    // never replace a newer program (an update) with an older download
    if exe.exists()
        && let (Some(there), Ok(mine)) = (version::of(exe), semver::Version::parse(&version::own()))
        && there > mine
    {
        return Ok(());
    }
    let temp = exe.with_extension(format!("install-{}", std::process::id()));
    fs::copy(&me, &temp).map_err(fail("write", &temp))?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(&temp, fs::Permissions::from_mode(0o755)).map_err(fail("set permissions of", &temp))?;
    }
    // Windows: a running .exe can be renamed but not overwritten
    #[cfg(windows)]
    if exe.exists() {
        let aside = exe.with_extension("old");
        let _ = fs::remove_file(&aside);
        fs::rename(exe, &aside).map_err(fail("replace", exe))?;
    }
    fs::rename(&temp, exe).map_err(fail("replace", exe))
}

/// One quoted argument of a desktop entry's Exec line: field codes (%%), Exec quoting, then string escaping.
#[cfg(unix)]
fn exec_arg(s: &str) -> String {
    let mut quoted = String::new();
    for c in s.chars() {
        match c {
            '%' => quoted.push_str("%%"),
            '\\' | '"' | '`' | '$' => {
                quoted.push('\\');
                quoted.push(c);
            }
            _ => quoted.push(c),
        }
    }
    format!("\"{}\"", quoted.replace('\\', "\\\\"))
}

/// Every name the desktop file can have: the usual one, and a flatpak browser's (see Browser::window_id).
#[cfg(unix)]
fn desktop_files() -> Result<Vec<PathBuf>, String> {
    let apps = paths::share()?.join("applications");
    let mut files = vec![apps.join("clad-desktop.desktop")];
    for id in browser::FLATPAK {
        let flatpak = Browser {
            kind: Kind::Flatpak,
            program: id.to_string(),
        };
        files.push(apps.join(format!("{}.desktop", flatpak.window_id()?)));
    }
    Ok(files)
}

#[cfg(unix)]
fn shortcuts(browser: &Browser, exe: &Path, icon: &Path) -> Result<(), String> {
    desktop_entry(browser, exe, icon, true)?;
    url_handler(exe, true)
}

/// The hidden desktop file that opens clad-desktop: links.
#[cfg(unix)]
const HANDLER: &str = "clad-desktop-url.desktop";

#[cfg(unix)]
fn url_handler(exe: &Path, always: bool) -> Result<(), String> {
    let exe = exe.to_str().ok_or("The home folder's name is not valid UTF-8.")?;
    let apps = paths::share()?.join("applications");
    let file = apps.join(HANDLER);
    let mime = format!("x-scheme-handler/{SCHEME}");
    let entry = format!(
        "[Desktop Entry]\nType=Application\nVersion=1.0\nName=Clad\nExec={exe_arg} --open-url %u\nTerminal=false\n\
         NoDisplay=true\nMimeType={mime};\n",
        exe_arg = exec_arg(exe)
    );
    if !always && fs::read(&file).ok().as_deref() == Some(entry.as_bytes()) {
        return Ok(());
    }
    fs::create_dir_all(&apps).map_err(fail("create", &apps))?;
    fs::write(&file, entry).map_err(fail("write", &file))?;
    refresh(&apps);
    let _ = std::process::Command::new("xdg-mime")
        .args(["default", HANDLER, &mime])
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .status();
    Ok(())
}

/// Takes back what `xdg-mime default` noted (it has no command for that).
#[cfg(unix)]
fn forget_handler() {
    let config = std::env::var_os("XDG_CONFIG_HOME")
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
        .or_else(|| paths::home().ok().map(|h| h.join(".config")));
    let Some(list) = config.map(|c| c.join("mimeapps.list")) else {
        return;
    };
    let Ok(text) = fs::read_to_string(&list) else { return };
    let ours = format!("x-scheme-handler/{SCHEME}=");
    if text.contains(&ours) {
        let kept: String = text.split_inclusive('\n').filter(|l| !l.starts_with(&ours)).collect();
        let _ = fs::write(list, kept);
    }
}

/// Brings an existing desktop file up to date at a start; one the user removed stays away. A failure never stops the start.
#[cfg(unix)]
pub fn refresh_shortcut(browser: &Browser) {
    let (Ok(base), Ok(exe), Ok(files)) = (paths::base(), paths::installed_exe(), desktop_files()) else {
        return;
    };
    // hidden, so also without a menu entry: the Settings page's button must not be a dead one
    let _ = url_handler(&exe, false);
    if files.iter().any(|f| f.exists()) {
        let _ = desktop_entry(browser, &exe, &base.join(ICON.0), false);
    }
}

/// Writes the desktop file (unless `always`, only if it differs) and removes it under any other name.
#[cfg(unix)]
fn desktop_entry(browser: &Browser, exe: &Path, icon: &Path, always: bool) -> Result<(), String> {
    let (exe, icon) = exe
        .to_str()
        .zip(icon.to_str())
        .ok_or("The home folder's name is not valid UTF-8.")?;
    // (nothing in it needs escaping: file_url percent-encodes a backslash)
    let class = browser.window_id()?;
    let name = match browser.kind {
        Kind::Flatpak => format!("{class}.desktop"),
        _ => "clad-desktop.desktop".to_string(),
    };
    let apps = paths::share()?.join("applications");
    let file = apps.join(name);
    fs::create_dir_all(&apps).map_err(fail("create", &apps))?;
    let run = exec_arg(exe);
    let entry = format!(
        "[Desktop Entry]\nType=Application\nVersion=1.0\nName=Clad\nComment=Connect to a Clad server\nExec={run}\n\
         Icon={icon}\nTerminal=false\nCategories=Graphics;\nStartupWMClass={class}\nActions=switch-server;\n\n\
         [Desktop Action switch-server]\nName=Switch server\nExec={run} --switch-server\n"
    );
    let mut changed = false;
    if always || fs::read(&file).ok().as_deref() != Some(entry.as_bytes()) {
        let temp = apps.join(format!("clad-desktop.tmp-{}", std::process::id()));
        fs::write(&temp, entry)
            .and_then(|()| fs::rename(&temp, &file))
            .map_err(|e| {
                let _ = fs::remove_file(&temp);
                fail("write", &file)(e)
            })?;
        changed = true;
    }
    for other in desktop_files()?.iter().filter(|f| **f != file) {
        changed |= fs::remove_file(other).is_ok();
    }
    if changed {
        refresh(&apps);
    }
    Ok(())
}

#[cfg(unix)]
fn refresh(apps: &Path) {
    let _ = std::process::Command::new("update-desktop-database")
        .arg(apps)
        .stderr(std::process::Stdio::null())
        .status();
}

/// Removes what was installed, including the browser profile (saved address and Clad login).
pub fn uninstall() -> Result<String, String> {
    let base = paths::base()?;
    if !base.join(STATE).exists() {
        return Ok("Clad desktop is not installed.".into());
    }
    // the launcher runs while a window is open
    if base.join(app::LOCK).exists() && chooser::held(&base.join(app::LOCK))?.is_none() {
        return Err("Close Clad first.".into());
    }
    #[cfg(target_os = "linux")]
    let local = crate::local::uninstall(&base)?;
    #[cfg(not(target_os = "linux"))]
    let local = String::new();
    // the profiles first: Windows locks them while Clad is open, and then nothing else should go
    // (only in our own folders; on Windows that is the program's, which has another name)
    if let Some((_, data)) = remembered(&base)
        && (data == base || data.file_name() == Some("clad-desktop".as_ref()))
    {
        for profile in [data.join(prefs::POPUP), data.join(prefs::LOCAL), data.join(prefs::WEB)] {
            if profile.exists() {
                fs::remove_dir_all(&profile)
                    .map_err(|_| "Could not delete the profile. Close all Clad windows and try again.")?;
            }
        }
        let _ = fs::remove_file(data.join("connect.html"));
        if data != base {
            let _ = fs::remove_dir(&data);
        }
    }
    let exe = paths::installed_exe()?;
    remove_shortcuts(&exe)?;
    for name in [
        ICON.0,
        STATE,
        "gtk-look",
        "gtk-look-local",
        "mode",
        "switch.lock",
        app::LOCK,
        app::CONTROL,
        crate::servers::FILE,
        "told-restart",
        "connect.html",
        "update.lock",
        crate::update::NOTE,
        popup::LOOKED,
        "last-check",
        "popup.lock",
        "later",
    ] {
        let _ = fs::remove_file(base.join(name));
    }
    for entry in fs::read_dir(&base).into_iter().flatten().flatten() {
        if entry.file_name().to_string_lossy().starts_with("clad-desktop.") && entry.path() != exe {
            let _ = fs::remove_file(entry.path());
        }
    }
    remove_program(&base, &exe);
    Ok(format!(
        "Clad desktop is removed, with its profile: the saved address and the login in the app are deleted. \
        Nothing changes on the computer that runs Clad.{local}"
    ))
}

#[cfg(unix)]
fn remove_shortcuts(_exe: &Path) -> Result<(), String> {
    for file in desktop_files()? {
        let _ = fs::remove_file(file);
    }
    let _ = fs::remove_file(paths::share()?.join("applications").join(HANDLER));
    forget_handler();
    refresh(&paths::share()?.join("applications"));
    Ok(())
}

#[cfg(unix)]
fn remove_program(base: &Path, exe: &Path) {
    let _ = fs::remove_file(exe);
    let _ = fs::remove_dir(base); // only if nothing else is in it
}

#[cfg(windows)]
fn remove_program(base: &Path, exe: &Path) {
    use std::os::windows::process::CommandExt;
    if fs::remove_file(exe).is_ok() {
        let _ = fs::remove_dir(base);
        return;
    }
    // it is this running program: a hidden cmd removes it a moment after we are gone
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    let script = format!(
        "/d /c ping -n 3 127.0.0.1 >nul & del /f /q \"{}\" & rmdir \"{}\"",
        exe.display(),
        base.display()
    );
    let _ = std::process::Command::new("cmd.exe")
        .raw_arg(script)
        .current_dir(std::env::temp_dir())
        .creation_flags(CREATE_NO_WINDOW)
        .spawn();
}

#[cfg(windows)]
mod win;
#[cfg(windows)]
pub use win::register_scheme;
#[cfg(windows)]
use win::{remove_shortcuts, shortcuts};

#[cfg(all(test, unix))]
mod tests {
    #[test]
    fn exec_arguments_are_quoted() {
        assert_eq!(super::exec_arg("/a b/clad"), "\"/a b/clad\"");
        assert_eq!(
            super::exec_arg(r#"/100%/$x/`y`/"z"/\"#),
            r#""/100%%/\\$x/\\`y\\`/\\"z\\"/\\\\""#
        );
    }
}
