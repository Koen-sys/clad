//! The chooser: one list of This PC (Linux x86_64) and the saved servers, in a window of its own (contract 46). The page is
//! served by the program (shell.rs), which stays until something is picked or the window is closed.
use std::fs::{self, File};
use std::path::{Path, PathBuf};
use std::process::Child;
use std::sync::atomic::{AtomicBool, Ordering};
use std::thread;
use std::time::{Duration, Instant};

use crate::browser::Browser;
use crate::servers::{self, Server, Servers};
use crate::shell::{self, Choice, Shell, View};
use crate::{paths, prefs};

const MODE: &str = "mode";
/// Held while a switch's chooser is open: two clicks show one.
const SWITCHING: &str = "switch.lock";
pub const STEP: Duration = Duration::from_millis(100);

/// SIGTERM or SIGINT arrived (local mode catches them): stop the server and end.
pub static STOP: AtomicBool = AtomicBool::new(false);

#[derive(Clone, Copy, PartialEq)]
pub enum Mode {
    Local,
    Web,
}

/// What the user chose last (which server: servers.json).
pub fn mode() -> Option<Mode> {
    match fs::read_to_string(paths::base().ok()?.join(MODE)).ok()?.trim() {
        "local" => Some(Mode::Local),
        "web" => Some(Mode::Web),
        _ => None,
    }
}

pub fn remember(mode: Mode) {
    if let Ok(base) = paths::base() {
        let name = if mode == Mode::Local { "local" } else { "web" };
        let _ = fs::write(base.join(MODE), name);
    }
}

#[derive(Clone, Copy, PartialEq)]
pub enum Ask {
    /// open what was used last
    #[cfg_attr(not(target_os = "linux"), allow(dead_code))]
    No,
    /// nothing to open directly
    Start,
    /// the user asked for the chooser
    Switch,
}

pub enum Picked {
    Local,
    Server(Server),
    Closed,
}

/// An earlier app kept its one address in the connect page's storage, in the web profile: only a window of that profile can
/// read it. True while that has not been taken over.
fn must_migrate(browser: &Browser, base: &Path) -> Result<bool, String> {
    Ok(Servers::load(base).is_none() && browser.dir()?.join(prefs::WEB).join("Default").is_dir())
}

/// At a start, an earlier app's user goes on to the server without seeing the list.
fn goes_on(ask: Ask) -> bool {
    ask == Ask::Start && (!shell::LOCAL || mode() == Some(Mode::Web))
}

pub fn first_view(browser: &Browser, base: &Path, ask: Ask) -> Result<View, String> {
    Ok(if goes_on(ask) && must_migrate(browser, base)? {
        View::wait("Starting Clad")
    } else {
        View::Choose(String::new())
    })
}

/// A window showing our own page or a local server.
pub struct Window {
    child: Child,
    pub profile: PathBuf,
    checked: Instant,
    gone_since: Option<Instant>,
}

impl Window {
    fn of(child: Child, profile: PathBuf) -> Window {
        Window {
            child,
            profile,
            checked: Instant::now(),
            gone_since: None,
        }
    }

    pub fn open(browser: &Browser, go: &str) -> Result<Window, String> {
        let child = browser.open_local(go)?;
        Ok(Window::of(child, browser.dir()?.join(prefs::LOCAL)))
    }

    /// The window of the chooser.
    pub fn chooser(browser: &Browser, base: &Path, shell: &Shell) -> Result<Window, String> {
        if !must_migrate(browser, base)? {
            return Window::open(browser, shell.url());
        }
        shell.expect_migration();
        let child = browser.open_migrating(shell.url())?;
        Ok(Window::of(child, browser.dir()?.join(prefs::WEB)))
    }

    /// Has the user closed it? While it shows our own page, that page stops asking. Afterwards, the browser ends: the
    /// process that was started, and no other one has this profile (it may have handed the window to a running one).
    pub fn closed(&mut self, shell: &Shell) -> bool {
        if STOP.load(Ordering::Relaxed) || shell.silent() {
            return true;
        }
        if matches!(self.child.try_wait(), Ok(None)) {
            return false;
        }
        if self.checked.elapsed() >= Duration::from_millis(500) {
            self.checked = Instant::now();
            if prefs::in_use(&self.profile) {
                self.gone_since = None;
            } else {
                self.gone_since.get_or_insert_with(Instant::now);
            }
        }
        // a browser that only hands over may take a moment to be there
        let grace = if shell.seen() { 1 } else { 10 };
        self.gone_since
            .is_some_and(|since| since.elapsed() >= Duration::from_secs(grace))
    }

    /// Ends the browser that was started for this window (its profile holds nothing else).
    #[cfg(target_os = "linux")]
    pub fn end(&mut self) {
        if !matches!(self.child.try_wait(), Ok(None)) {
            return;
        }
        // SAFETY: the child is not reaped yet, so its process group is still its own
        unsafe { libc::kill(-(self.child.id() as libc::pid_t), libc::SIGTERM) };
        let start = Instant::now();
        while matches!(self.child.try_wait(), Ok(None)) && start.elapsed() < Duration::from_secs(3) {
            thread::sleep(STEP);
        }
    }
}

/// Waits for a button of the page; None: the window was closed.
pub fn choice(shell: &Shell, window: &mut Window) -> Option<Choice> {
    loop {
        if let Some(choice) = shell.take_choice(STEP) {
            return Some(choice);
        }
        if window.closed(shell) {
            return None;
        }
    }
}

/// Waits until something of the list is picked.
pub fn choose(shell: &Shell, window: &mut Window, base: &Path, ask: Ask) -> Picked {
    loop {
        match choice(shell, window) {
            None => return Picked::Closed,
            Some(Choice::Local) => return Picked::Local,
            Some(Choice::Server(url)) => {
                if let Some(server) = Servers::load(base).and_then(|s| s.get(&url).cloned()) {
                    return Picked::Server(server);
                }
            }
            Some(Choice::Migrated) => {
                let last = Servers::load(base).and_then(|s| s.last().cloned());
                let mut note = String::new();
                if let Some(server) = last.filter(|_| goes_on(ask)) {
                    if servers::probe(vec![server.url.clone()]).is_some() {
                        return Picked::Server(server);
                    }
                    note = format!("Can't reach {}.", server.title());
                }
                shell.show(View::Choose(note));
            }
            Some(Choice::Retry) => {}
        }
    }
}

/// Lets the page take the last thing it was told.
pub fn settle(shell: &Shell) {
    let start = Instant::now();
    while !shell.delivered() && !STOP.load(Ordering::Relaxed) && start.elapsed() < Duration::from_secs(20) {
        thread::sleep(STEP);
    }
    thread::sleep(Duration::from_millis(200));
}

/// The connect page takes the chooser's place. `switching`: a window of the server used before makes way.
pub fn open_server(
    browser: &Browser,
    shell: &Shell,
    window: &mut Window,
    server: &Server,
    switching: bool,
) -> Result<(), String> {
    remember_server(&server.url)?;
    let web = browser.dir()?.join(prefs::WEB);
    let ours = window.profile == web;
    // the profile's settings can only be written while its browser is not running (Windows: at a later start)
    #[cfg(target_os = "linux")]
    if switching || ours {
        prefs::end(&web);
    }
    #[cfg(not(target_os = "linux"))]
    let _ = switching;
    browser.open_server(server)?;
    shell.show(View::Close);
    // (on Linux our own page went with that browser)
    if !(ours && cfg!(target_os = "linux")) {
        settle(shell);
    }
    Ok(())
}

pub fn remember_server(url: &str) -> Result<(), String> {
    remember(Mode::Web);
    let base = paths::base()?;
    let mut list = Servers::load(&base).unwrap_or_default();
    if list.last != url {
        list.last = url.to_string();
        list.save(&base)?;
    }
    Ok(())
}

pub fn held(file: &Path) -> Result<Option<File>, String> {
    let file = File::options()
        .create(true)
        .truncate(false)
        .write(true)
        .open(file)
        .map_err(|e| format!("could not lock: {e}"))?;
    Ok(file.try_lock().is_ok().then_some(file))
}

pub fn hold_switch(base: &Path) -> Result<Option<File>, String> {
    held(&base.join(SWITCHING))
}

/// The chooser where there is no local mode. True: a server was opened.
pub fn run(browser: &Browser, ask: Ask) -> Result<bool, String> {
    let base = paths::base()?;
    let _switching = match ask {
        Ask::Switch => match hold_switch(&base)? {
            Some(lock) => Some(lock),
            None => return Ok(false),
        },
        _ => None,
    };
    let shell = Shell::start(first_view(browser, &base, ask)?, &base)?;
    let mut window = Window::chooser(browser, &base, &shell)?;
    match choose(&shell, &mut window, &base, ask) {
        Picked::Server(server) => {
            open_server(browser, &shell, &mut window, &server, ask == Ask::Switch)?;
            Ok(true)
        }
        _ => Ok(false),
    }
}
