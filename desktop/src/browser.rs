//! Finding an installed Chromium-based browser and starting it in app mode on the connect page.
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use crate::paths;
use crate::servers::Server;

const PAGE: &str = include_str!("../connect.html");
#[cfg(unix)]
pub const FLATPAK: [&str; 5] = [
    "com.google.Chrome",
    "org.chromium.Chromium",
    "com.brave.Browser",
    "com.microsoft.Edge",
    "com.vivaldi.Vivaldi",
];

/// No first-run pages, "default browser?", search engine choice, "Restore pages?" or permission questions (contract 52; the
/// rest of that is in the profile, prefs.rs).
const QUIET: [&str; 5] = [
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-search-engine-choice-screen",
    "--hide-crash-restore-bubble",
    "--deny-permission-prompts",
];

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Kind {
    Native,
    #[cfg_attr(windows, allow(dead_code))]
    Flatpak,
    #[cfg_attr(windows, allow(dead_code))]
    Snap,
}

impl Kind {
    pub fn name(self) -> &'static str {
        match self {
            Kind::Native => "native",
            Kind::Flatpak => "flatpak",
            Kind::Snap => "snap",
        }
    }

    pub fn parse(s: &str) -> Option<Kind> {
        [Kind::Native, Kind::Flatpak, Kind::Snap]
            .into_iter()
            .find(|k| k.name() == s)
    }
}

#[derive(Debug)]
pub struct Browser {
    pub kind: Kind,
    /// a path, or a flatpak id
    pub program: String,
}

impl Browser {
    /// Where this browser can read the page and keep the profile.
    pub fn dir(&self) -> Result<PathBuf, String> {
        match self.kind {
            Kind::Native => paths::base(),
            // snap and flatpak browsers cannot read hidden folders in the home folder: use the browser's own folder
            #[cfg(unix)]
            Kind::Flatpak => Ok(paths::home()?
                .join(".var/app")
                .join(&self.program)
                .join("data/clad-desktop")),
            #[cfg(unix)]
            Kind::Snap => {
                let name = Path::new(&self.program).file_name().unwrap_or_default();
                Ok(paths::home()?.join("snap").join(name).join("common/clad-desktop"))
            }
            #[cfg(windows)]
            _ => paths::base(),
        }
    }

    /// Writes the connect page (so that an update brings its new page) and starts the browser on it, for `server`.
    /// `door`: the launcher's page, for the Settings page's list.
    pub fn open_server(&self, server: &Server, door: Option<&str>) -> Result<std::process::Child, String> {
        let dir = self.dir()?;
        std::fs::create_dir_all(&dir).map_err(|e| format!("Cannot create {}: {e}", dir.display()))?;
        let url = format!(
            "{}#open={}&name={}&{}",
            file_url(&write_page(&dir)?),
            encode(&server.url),
            encode(server.title()),
            handover(&server.url, door)?
        );
        self.window(&url)
    }

    /// A window on the launcher's own page `go` (on 127.0.0.1). It starts on the connect page, which goes on there: so it
    /// has the same name as every other window of the app.
    pub fn open_go(&self, go: &str) -> Result<std::process::Child, String> {
        let dir = self.dir()?;
        std::fs::create_dir_all(&dir).map_err(|e| format!("Cannot create {}: {e}", dir.display()))?;
        let url = format!("{}#go={go}", file_url(&write_page(&dir)?));
        self.window(&url)
    }

    /// The app's window. There is one profile for every server and the launcher's pages, so that a window can go from one to
    /// another.
    fn window(&self, url: &str) -> Result<std::process::Child, String> {
        let system = self.system_frame();
        crate::prefs::apply(&self.dir()?.join(crate::prefs::WEB), system);
        self.show(url, crate::prefs::WEB, system, &["--start-maximized"])
    }

    /// Opens the small update window. It has a profile of its own, made new each time: a running browser applies its own
    /// --start-maximized to every later window, so in the app's profile it would be maximized (and can crash there).
    pub fn show_popup(&self, url: &str) -> Result<(), String> {
        let system = self.system_frame();
        crate::prefs::fresh(&self.dir()?, system);
        self.show(url, crate::prefs::POPUP, system, &["--window-size=420,300"])
            .map(drop)
    }

    /// Before version 160 Chromium draws a title bar of its own that is not GNOME's. As an X11 window without that frame,
    /// GNOME draws its real one. Only for a native browser whose version number is Chromium's.
    #[cfg(unix)]
    fn system_frame(&self) -> bool {
        let vivaldi = || {
            let name = Path::new(&self.program).file_name();
            name.is_some_and(|n| n.to_string_lossy().to_ascii_lowercase().contains("vivaldi"))
        };
        let gnome = || {
            std::env::var("XDG_CURRENT_DESKTOP")
                .is_ok_and(|all| all.split(':').any(|d| d.eq_ignore_ascii_case("GNOME")))
        };
        if self.kind != Kind::Native
            || vivaldi()
            || !gnome()
            || std::env::var_os("DISPLAY").is_none_or(|d| d.is_empty())
        {
            return false;
        }
        Command::new(&self.program)
            .arg("--version")
            .stdin(Stdio::null())
            .stderr(Stdio::null())
            .output()
            .ok()
            .filter(|out| out.status.success())
            .and_then(|out| major(&String::from_utf8_lossy(&out.stdout)))
            .is_some_and(|v| v < 160)
    }

    #[cfg(windows)]
    fn system_frame(&self) -> bool {
        false
    }

    /// The name of the app window (X11 class and Wayland app id), and so the desktop file's StartupWMClass.
    #[cfg(unix)]
    pub fn window_id(&self) -> Result<String, String> {
        Ok(window_id(self.kind, &self.program, &self.dir()?.join("connect.html")))
    }

    /// Opens `url` as an app window, with one of this program's own profiles.
    fn show(&self, url: &str, profile: &str, system_frame: bool, more: &[&str]) -> Result<std::process::Child, String> {
        let dir = self.dir()?;
        #[cfg(unix)]
        let class = self.window_id()?;
        #[cfg(windows)]
        let class = "clad-desktop";
        let mut command = match self.kind {
            Kind::Flatpak => {
                let mut c = Command::new("flatpak");
                // GNOME matches a flatpak's window only to a desktop file named "<flatpak id>.…"
                let prefix = format!("--env=CHROME_WEB_APP_DESKTOP_ID_PREFIX={}.", self.program);
                c.args(["run", &prefix, &self.program]);
                c
            }
            _ => Command::new(&self.program),
        };
        let mut data = std::ffi::OsString::from("--user-data-dir=");
        data.push(dir.join(profile));
        // --class gives the window the name in StartupWMClass; where Wayland ignores it, the name is the same anyway (see
        // window_id). No GPU or security switches.
        command
            .arg(format!("--app={url}"))
            .arg(data)
            .arg(format!("--class={class}"))
            .args(QUIET)
            .args(more)
            .args(system_frame.then_some("--ozone-platform=x11"))
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        #[cfg(unix)]
        std::os::unix::process::CommandExt::process_group(&mut command, 0);
        command
            .spawn()
            .map_err(|e| format!("Cannot start {}: {e}", self.program))
    }

    /// Is this still installed?
    pub fn usable(&self) -> bool {
        match self.kind {
            #[cfg(unix)]
            Kind::Native => executable(Path::new(&self.program)) && !is_snap(Path::new(&self.program)),
            #[cfg(windows)]
            Kind::Native => Path::new(&self.program).is_file(),
            #[cfg(unix)]
            Kind::Flatpak => Command::new("flatpak")
                .args(["info", &self.program])
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .status()
                .is_ok_and(|s| s.success()),
            #[cfg(unix)]
            Kind::Snap => executable(Path::new(&self.program)),
            #[cfg(windows)]
            _ => false,
        }
    }
}

/// What an address's fragment carries for the Settings page (web/appmark.js): the list, and which entry this window is.
pub fn handover(on: &str, door: Option<&str>) -> Result<String, String> {
    Ok(format!(
        "servers={}",
        encode(&crate::servers::handover(&paths::base()?, on, door))
    ))
}

/// Where the window goes for a saved server, as the connect page does it: the app's marks in the query (for Clad's pages,
/// web/appmark.js), the list in the fragment, which is not sent to the server.
pub fn server_url(server: &Server, door: &str) -> Result<String, String> {
    Ok(format!(
        "{}/?app=1&appv={}&appname={}#{}",
        server.url,
        crate::version::own(),
        encode(server.title()),
        handover(&server.url, Some(door))?
    ))
}

/// The connect page in `dir`, written again when an update brought a new one.
fn write_page(dir: &Path) -> Result<PathBuf, String> {
    let page = dir.join("connect.html");
    let text = PAGE.replace(
        "const APPV = '';",
        &format!("const APPV = '{}';", crate::version::own()),
    );
    if std::fs::read(&page).ok().as_deref() != Some(text.as_bytes()) {
        std::fs::write(&page, text).map_err(|e| format!("Cannot write {}: {e}", page.display()))?;
    }
    Ok(page)
}

/// The app id Chromium itself gives an --app window of a file on Wayland: from the executable and the URL's path.
/// Browsers that ignore --class there show that one, so it is the one used everywhere.
#[cfg(unix)]
fn window_id(kind: Kind, program: &str, page: &Path) -> String {
    let name = match kind {
        Kind::Flatpak => program,
        _ => Path::new(program)
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or(program),
    };
    let exe = [
        ("brave", "brave"),
        ("Brave", "brave"),
        ("edge", "msedge"),
        ("Edge", "msedge"),
    ]
    .into_iter()
    .chain([("vivaldi", "vivaldi"), ("Vivaldi", "vivaldi")])
    .find_map(|(part, exe)| name.contains(part).then_some(exe))
    .unwrap_or("chrome");
    let url = file_url(page);
    let path = url.trim_start_matches("file://").replace('/', "_");
    let id = format!("{exe}-_{path}-Default");
    match kind {
        Kind::Flatpak => format!("{program}.{id}"),
        _ => id,
    }
}

/// The major number in what `--version` says, such as "Brave Browser 159.1.101.68 unknown".
#[cfg(unix)]
fn major(version: &str) -> Option<u32> {
    let number = version
        .split_whitespace()
        .find(|t| t.starts_with(|c: char| c.is_ascii_digit()))?;
    number.split('.').next()?.parse().ok()
}

#[cfg(unix)]
fn executable(path: &Path) -> bool {
    use std::os::unix::fs::PermissionsExt;
    path.metadata()
        .is_ok_and(|m| m.is_file() && m.permissions().mode() & 0o111 != 0)
}

/// A /snap/bin command, or the wrapper script Ubuntu installs as chromium-browser.
#[cfg(unix)]
fn is_snap(path: &Path) -> bool {
    use std::io::Read;
    if let Ok(real) = path.canonicalize()
        && (real.starts_with("/snap") || real == Path::new("/usr/bin/snap"))
    {
        return true;
    }
    let mut head = [0u8; 4096];
    let n = std::fs::File::open(path)
        .and_then(|mut f| f.read(&mut head))
        .unwrap_or(0);
    head[..n].starts_with(b"#!") && head[..n].windows(10).any(|w| w == b"/snap/bin/")
}

/// Native browsers first, then flatpak and snap.
#[cfg(unix)]
pub fn find() -> Option<Browser> {
    const NATIVE: [&str; 10] = [
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
        "brave-browser",
        "brave",
        "microsoft-edge",
        "microsoft-edge-stable",
        "vivaldi",
        "vivaldi-stable",
    ];
    let path = std::env::var_os("PATH").unwrap_or_default();
    for name in NATIVE {
        if let Some(found) = std::env::split_paths(&path)
            .map(|d| d.join(name))
            .find(|p| p.is_absolute() && executable(p))
        {
            let browser = Browser {
                kind: Kind::Native,
                program: found.to_str()?.to_string(),
            };
            if browser.usable() {
                return Some(browser);
            }
        }
    }
    let flatpak = FLATPAK.into_iter().map(|id| Browser {
        kind: Kind::Flatpak,
        program: id.to_string(),
    });
    let snap_bin = paths::test_env("CLAD_SNAP_BIN")
        .map(PathBuf::from)
        .unwrap_or_else(|| "/snap/bin".into());
    let snap = ["chromium", "brave"].into_iter().filter_map(|name| {
        Some(Browser {
            kind: Kind::Snap,
            program: snap_bin.join(name).to_str()?.to_string(),
        })
    });
    flatpak.chain(snap).find(Browser::usable)
}

/// Edge first (it comes with Windows), then Chrome and Brave.
#[cfg(windows)]
pub fn find() -> Option<Browser> {
    if let Some(path) = paths::test_env("CLAD_DESKTOP_TEST_BROWSER") {
        return Some(Browser {
            kind: Kind::Native,
            program: path.to_string_lossy().into_owned(),
        })
        .filter(Browser::usable);
    }
    [
        ("msedge.exe", r"Microsoft\Edge\Application"),
        ("chrome.exe", r"Google\Chrome\Application"),
        ("brave.exe", r"BraveSoftware\Brave-Browser\Application"),
    ]
    .into_iter()
    .find_map(|(exe, sub)| {
        let in_folders = ["ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"]
            .into_iter()
            .filter_map(std::env::var_os)
            .map(|root| PathBuf::from(root).join(sub).join(exe))
            .find(|p| p.is_file());
        let program = in_folders.or_else(|| app_path(exe).filter(|p| p.is_file()))?;
        Some(Browser {
            kind: Kind::Native,
            program: program.to_str()?.to_string(),
        })
    })
}

/// The registry's "App Paths" entry.
#[cfg(windows)]
fn app_path(exe: &str) -> Option<PathBuf> {
    use windows::Win32::System::Registry::{HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE, RRF_RT_REG_SZ, RegGetValueW};
    use windows::core::{HSTRING, PCWSTR};
    let key = HSTRING::from(format!(r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}"));
    [HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE].into_iter().find_map(|hive| {
        let mut buf = [0u16; 1024];
        let mut size = std::mem::size_of_val(&buf) as u32;
        // SAFETY: the buffer and its size in bytes belong together
        let status = unsafe {
            RegGetValueW(
                hive,
                &key,
                PCWSTR::null(),
                RRF_RT_REG_SZ,
                None,
                Some(buf.as_mut_ptr().cast()),
                Some(&mut size),
            )
        };
        status.ok().ok()?;
        let len = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
        Some(PathBuf::from(String::from_utf16_lossy(&buf[..len]).trim_matches('"')))
    })
}

/// Every byte that is not plainly safe, percent-encoded.
fn encode(text: &str) -> String {
    let safe = |b: &u8| b.is_ascii_alphanumeric() || b"._~-".contains(b);
    text.bytes()
        .map(|b| {
            if safe(&b) {
                (b as char).to_string()
            } else {
                format!("%{b:02X}")
            }
        })
        .collect()
}

/// file:// URL with every byte that is not plainly safe percent-encoded.
pub fn file_url(path: &Path) -> String {
    #[cfg(unix)]
    let bytes = std::os::unix::ffi::OsStrExt::as_bytes(path.as_os_str()).to_vec();
    #[cfg(windows)]
    let bytes = format!("/{}", path.to_string_lossy().replace('\\', "/")).into_bytes();
    let mut url = String::from("file://");
    for b in bytes {
        if b.is_ascii_alphanumeric() || b"/._~-".contains(&b) || (cfg!(windows) && b == b':') {
            url.push(b as char);
        } else {
            url.push_str(&format!("%{b:02X}"));
        }
    }
    url
}

#[cfg(test)]
mod tests {
    use super::*;

    #[cfg(unix)]
    #[test]
    fn window_ids_are_chromiums_own() {
        let page = Path::new("/home/u/sp ace/~x/.local/share/clad-desktop/connect.html");
        let path = "_home_u_sp%20ace_~x_.local_share_clad-desktop_connect.html";
        for (program, exe) in [
            ("/usr/bin/brave-browser", "brave"),
            ("/usr/bin/google-chrome-stable", "chrome"),
            ("/usr/bin/chromium", "chrome"),
            ("/usr/bin/microsoft-edge", "msedge"),
            ("/usr/bin/vivaldi-stable", "vivaldi"),
        ] {
            assert_eq!(window_id(Kind::Native, program, page), format!("{exe}-_{path}-Default"));
        }
        assert_eq!(
            window_id(Kind::Snap, "/snap/bin/brave", page),
            format!("brave-_{path}-Default")
        );
        for (id, exe) in [("com.brave.Browser", "brave"), ("com.microsoft.Edge", "msedge")] {
            assert_eq!(
                window_id(Kind::Flatpak, id, page),
                format!("{id}.{exe}-_{path}-Default")
            );
        }
        assert_eq!(
            window_id(Kind::Flatpak, "org.chromium.Chromium", page),
            format!("org.chromium.Chromium.chrome-_{path}-Default")
        );
    }

    #[cfg(unix)]
    #[test]
    fn major_versions_are_read() {
        for (said, want) in [
            ("Brave Browser 159.1.101.68 unknown\n", Some(159)),
            ("Google Chrome 161.0.8219.4 \n", Some(161)),
            ("Chromium 160.0.1 built on Debian 13", Some(160)),
            ("Chromium unknown", None),
            ("Chromium 15x.0", None),
            ("", None),
        ] {
            assert_eq!(major(said), want, "{said}");
        }
    }

    #[test]
    fn file_urls_are_encoded() {
        #[cfg(unix)]
        assert_eq!(
            file_url(Path::new("/home/a b/#1 100%/é.html")),
            "file:///home/a%20b/%231%20100%25/%C3%A9.html"
        );
        #[cfg(windows)]
        assert_eq!(
            file_url(Path::new(r"C:\Users\John Doe\x#.html")),
            "file:///C:/Users/John%20Doe/x%23.html"
        );
    }
}
