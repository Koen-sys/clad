//! The chooser: one list of This PC (Linux x86_64) and the saved servers (contract 46), and the app's window as the launcher
//! (app.rs) sees it.
use std::fs::{self, File};
use std::path::Path;
use std::process::Child;
use std::sync::atomic::{AtomicBool, Ordering};
use std::thread;
use std::time::{Duration, Instant};

use crate::browser::Browser;
use crate::servers::Servers;
use crate::shell::{self, Shell, View};
use crate::{paths, prefs};

const MODE: &str = "mode";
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
    No,
    /// the user asked for the chooser
    Switch,
    /// after an update from Settings: the window is there already and comes by itself
    Resume,
}

/// An earlier app kept its one address in the connect page's storage, in the web profile: only a window of that profile can
/// read it. True while that has not been taken over.
pub fn must_migrate(browser: &Browser, base: &Path) -> Result<bool, String> {
    Ok(Servers::load(base).is_none() && browser.dir()?.join(prefs::WEB).join("Default").is_dir())
}

/// At a start, an earlier app's user goes on to the server without seeing the list.
pub fn goes_on(ask: Ask) -> bool {
    ask == Ask::No && (!shell::LOCAL || mode() == Some(Mode::Web))
}

pub fn first_view(browser: &Browser, base: &Path, ask: Ask) -> Result<View, String> {
    Ok(if goes_on(ask) && must_migrate(browser, base)? {
        View::wait("Starting Clad")
    } else {
        View::Choose(String::new())
    })
}

/// The app's window.
pub struct Window {
    /// None: the launcher before this one started it
    child: Option<Child>,
    profile: std::path::PathBuf,
    /// it has only shown our own page so far: the page no longer asking means it is closed
    pub fresh: bool,
    checked: Instant,
    gone_since: Option<Instant>,
}

impl Window {
    pub fn of(browser: &Browser, child: Child, fresh: bool) -> Result<Window, String> {
        Window::new(browser, Some(child), fresh)
    }

    /// The window that is open already; it has yet to show our page.
    pub fn adopt(browser: &Browser) -> Result<Window, String> {
        Window::new(browser, None, true)
    }

    fn new(browser: &Browser, child: Option<Child>, fresh: bool) -> Result<Window, String> {
        Ok(Window {
            child,
            profile: browser.dir()?.join(prefs::WEB),
            fresh,
            checked: Instant::now(),
            gone_since: None,
        })
    }

    /// Has the user closed it? The browser that was started has ended, and no other one has this profile (it may have handed
    /// the window to a running one).
    pub fn closed(&mut self, shell: &Shell) -> bool {
        if STOP.load(Ordering::Relaxed) || (self.fresh && shell.silent()) {
            return true;
        }
        if self.child.as_mut().is_some_and(|c| matches!(c.try_wait(), Ok(None))) {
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
        let grace = paths::test_env("CLAD_DESKTOP_TEST_GRACE_MS")
            .and_then(|v| v.to_str()?.parse().ok())
            .map_or(
                Duration::from_secs(if shell.seen() { 1 } else { 10 }),
                Duration::from_millis,
            );
        self.gone_since.is_some_and(|since| since.elapsed() >= grace)
    }

    /// Ends the app's browser: a window that another start, or a server that is gone, has to replace.
    #[cfg(target_os = "linux")]
    pub fn end(&mut self) {
        if let Some(child) = self.child.as_mut()
            && matches!(child.try_wait(), Ok(None))
        {
            // SAFETY: the child is not reaped yet, so its process group is still its own
            unsafe { libc::kill(-(child.id() as libc::pid_t), libc::SIGTERM) };
            let start = Instant::now();
            while matches!(child.try_wait(), Ok(None)) && start.elapsed() < Duration::from_secs(3) {
                thread::sleep(STEP);
            }
        }
        prefs::end(&self.profile);
    }

    /// (Windows: it stays, and the new one opens next to it.)
    #[cfg(not(target_os = "linux"))]
    pub fn end(&mut self) {}
}

/// Lets the page take the last thing it was told.
pub fn settle(shell: &Shell) {
    let start = Instant::now();
    while !shell.delivered() && !STOP.load(Ordering::Relaxed) && start.elapsed() < Duration::from_secs(20) {
        thread::sleep(STEP);
    }
    thread::sleep(Duration::from_millis(200));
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
