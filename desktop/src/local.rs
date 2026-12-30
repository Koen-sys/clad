//! Local mode (Linux x86_64): a Clad server of this computer's own, started with the app and stopped when its last window
//! is closed. The launcher stays running for that long. Until the server is ready, the window shows a small page served by
//! this program (local.html): the choice Local / Web, the download, errors.
mod runtime;
mod server;
mod shell;

use std::fs::{self, File};
use std::io::{BufRead, IsTerminal, Read, Write};
use std::net::{Ipv4Addr, TcpStream};
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};
use std::process::Child;
use std::sync::atomic::{AtomicBool, Ordering};
use std::thread;
use std::time::{Duration, Instant};

use crate::browser::Browser;
use crate::{paths, popup, prefs, version};
use shell::{Choice, Shell, View};

pub const SUPPORTED: bool = cfg!(target_arch = "x86_64");

const MODE: &str = "mode";
const LOCK: &str = "local.lock";
/// The running launcher's address (only this user can read it), for a switch asked for by another start.
const CONTROL: &str = "local-control";
/// Held while a switch's chooser is open: two clicks show one.
const SWITCHING: &str = "switch.lock";
const STEP: Duration = Duration::from_millis(100);

#[derive(Clone, Copy, PartialEq)]
pub enum Mode {
    Local,
    Web,
}

/// What the user chose last.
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

/// SIGTERM or SIGINT arrived: stop the server and end.
static STOP: AtomicBool = AtomicBool::new(false);

extern "C" fn on_signal(_: libc::c_int) {
    STOP.store(true, Ordering::Relaxed);
}

fn catch_signals() {
    // SAFETY: the handler only stores to an atomic
    unsafe {
        let handler = on_signal as extern "C" fn(libc::c_int) as libc::sighandler_t;
        libc::signal(libc::SIGTERM, handler);
        libc::signal(libc::SIGINT, handler);
        // closing the terminal it was started from must not take the server away under the window
        libc::signal(libc::SIGHUP, libc::SIG_IGN);
    }
}

/// The app's window of local mode.
struct Window {
    child: Child,
    profile: PathBuf,
    checked: Instant,
    gone_since: Option<Instant>,
}

impl Window {
    fn open(browser: &Browser, go: &str) -> Result<Window, String> {
        Ok(Window {
            child: browser.open_local(go)?,
            profile: browser.dir()?.join(prefs::LOCAL),
            checked: Instant::now(),
            gone_since: None,
        })
    }

    /// Has the user closed it? While it shows our own page, that page stops asking. Afterwards, the browser ends: the
    /// process that was started, and no other one has this profile (it may have handed the window to a running one).
    fn closed(&mut self, shell: &Shell) -> bool {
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
    fn end(&mut self) {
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
fn choice(shell: &Shell, window: &mut Window) -> Option<Choice> {
    loop {
        if let Some(choice) = shell.take_choice(STEP) {
            return Some(choice);
        }
        if window.closed(shell) {
            return None;
        }
    }
}

/// Lets the page take the last thing it was told.
fn settle(shell: &Shell) {
    let start = Instant::now();
    while !shell.delivered() && !STOP.load(Ordering::Relaxed) && start.elapsed() < Duration::from_secs(20) {
        thread::sleep(STEP);
    }
    thread::sleep(Duration::from_millis(200));
}

fn held(file: &Path) -> Result<Option<File>, String> {
    let file = File::options()
        .create(true)
        .truncate(false)
        .write(true)
        .open(file)
        .map_err(|e| format!("could not lock: {e}"))?;
    Ok(file.try_lock().is_ok().then_some(file))
}

/// Held while this user's local server runs.
fn lock(base: &Path) -> Result<Option<File>, String> {
    held(&base.join(LOCK))
}

/// The address of this program's page, noted for other starts while it is there.
struct Control(PathBuf);

impl Control {
    fn note(base: &Path, url: &str) -> Control {
        let file = base.join(CONTROL);
        let _ = fs::remove_file(&file);
        let mut options = File::options();
        options.write(true).create_new(true).mode(0o600);
        let _ = options.open(&file).and_then(|mut f| f.write_all(url.as_bytes()));
        Control(file)
    }
}

impl Drop for Control {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.0);
    }
}

/// Asks the launcher that runs the local server to show the chooser. False: there is none that can.
fn ask_running(base: &Path) -> bool {
    let post = || -> Option<bool> {
        let url = fs::read_to_string(base.join(CONTROL)).ok()?;
        let rest = url.strip_prefix("http://127.0.0.1:")?;
        let (port, path) = rest.split_at(rest.find('/')?);
        let mut stream = TcpStream::connect((Ipv4Addr::LOCALHOST, port.parse().ok()?)).ok()?;
        stream.set_read_timeout(Some(Duration::from_secs(10))).ok()?;
        let host = format!("127.0.0.1:{port}");
        let request = format!("POST {path}switch HTTP/1.1\r\nHost: {host}\r\nOrigin: http://{host}\r\n\r\n");
        stream.write_all(request.as_bytes()).ok()?;
        let mut reply = String::new();
        stream.read_to_string(&mut reply).ok()?;
        Some(reply.starts_with("HTTP/1.1 204"))
    };
    post() == Some(true)
}

/// A link to the local server with the app's version, for the Settings page (web/appmark.js). A fragment: it stays through
/// the login's redirect.
fn marked(url: &str) -> String {
    format!("{url}#appv={}", version::own())
}

/// `switch`: ask again. `installed`: this is the installed program, so it also looks for updates.
pub fn run(browser: &Browser, switch: bool, installed: bool) -> Result<(), String> {
    let mut switching = None;
    if switch {
        let base = paths::base()?;
        // a server runs: its own launcher stops it and asks
        if lock(&base)?.is_none() && ask_running(&base) {
            return Ok(());
        }
        switching = held(&base.join(SWITCHING))?;
        if switching.is_none() {
            return Ok(());
        }
    }
    thread::scope(|scope| {
        let at_start = || {
            if installed {
                scope.spawn(|| popup::at_start(browser));
            }
        };
        let result = session(browser, switching, at_start);
        if STOP.load(Ordering::Relaxed) {
            std::process::exit(0); // the server is stopped; an update window must not hold this up
        }
        result
    })
}

/// Web was chosen: the connect page takes this window's place. `change`: ask for the address.
fn to_web(browser: &Browser, shell: &Shell, change: bool) -> Result<(), String> {
    remember(Mode::Web);
    browser.open(change)?;
    shell.show(View::Close);
    settle(shell);
    Ok(())
}

/// `switching`: ask again; let go once that is answered.
fn session(browser: &Browser, switching: Option<File>, mut at_start: impl FnMut()) -> Result<(), String> {
    let base = paths::base()?;
    let ask = switching.is_some() || mode().is_none();
    // already running: one more window of the same server
    if !ask
        && lock(&base)?.is_none()
        && let Some(url) = server::running(&base)
    {
        return Window::open(browser, &marked(&url)).map(drop);
    }
    let shell = Shell::start(if ask { View::Choose } else { View::wait("Starting Clad") })?;
    let mut window = Window::open(browser, shell.url())?;
    if ask {
        let Some(chosen @ (Choice::Web | Choice::Local)) = choice(&shell, &mut window) else {
            return Ok(());
        };
        // a window on the other computer's Clad that is still open makes way
        let replaced = switching.is_some() && prefs::end(&browser.dir()?.join(prefs::WEB));
        if matches!(chosen, Choice::Web) {
            to_web(browser, &shell, replaced)?;
            at_start();
            return Ok(());
        }
        remember(Mode::Local);
    }
    drop(switching);
    let Some(_lock) = lock(&base)? else {
        match server::running(&base) {
            Some(url) => shell.show(View::Go(marked(&url))),
            None => shell.show(View::error("Clad is already starting.", "")),
        }
        settle(&shell);
        return Ok(());
    };
    let _control = Control::note(&base, shell.url());
    catch_signals();
    // read at the start: an update replaces the program file while this one runs
    let own = semver::Version::parse(&version::own()).map_err(|e| e.to_string())?;
    let data = paths::share()?.join("clad");
    let mut asked = false;
    loop {
        shell.show(View::wait("Starting Clad"));
        let started = runtime::ensure(&base, &own, &mut |text, percent| {
            shell.show(View::Wait { text, percent });
            !window.closed(&shell)
        })
        .and_then(|(dir, version)| {
            shell.show(View::wait("Starting Clad"));
            let server = server::Server::start(&base, &dir, &version, &data, &mut || window.closed(&shell))?;
            Ok((server, dir))
        });
        let mut server = match started {
            Ok((server, dir)) => {
                runtime::keep_only(&base, &dir);
                server
            }
            Err(e) => {
                if window.closed(&shell) {
                    return Ok(());
                }
                shell.show(View::error(&e, "Retry"));
                if choice(&shell, &mut window).is_none() {
                    return Ok(());
                }
                continue;
            }
        };
        shell.show(View::Go(marked(&server.login_url)));
        if !asked {
            asked = true;
            at_start();
        }
        let mut switch = false;
        while server.alive() && !switch {
            if window.closed(&shell) {
                server.stop();
                return Ok(());
            }
            switch = shell.take_switch();
            thread::sleep(STEP * 2);
        }
        // stops it, if it still runs
        drop(server);
        if switch {
            window.end();
            prefs::end(&window.profile);
            shell.show(View::Choose);
            window = Window::open(browser, shell.url())?;
            match choice(&shell, &mut window) {
                Some(Choice::Web) => return to_web(browser, &shell, false),
                Some(Choice::Local) => {
                    shell.take_switch(); // asked for again while the question was open
                    continue;
                }
                _ => return Ok(()),
            }
        }
        if window.closed(&shell) {
            return Ok(());
        }
        // the window shows a server that is gone: one with the message takes its place
        window.end();
        shell.show(View::error("Clad stopped.", "Restart"));
        window = Window::open(browser, shell.url())?;
        if choice(&shell, &mut window).is_none() {
            return Ok(());
        }
    }
}

/// A yes or no question in the terminal; `default` for just Enter.
fn confirm(question: &str, default: bool) -> bool {
    print!("{question} {} ", if default { "[Y/n]" } else { "[y/N]" });
    let _ = std::io::stdout().flush();
    let mut line = String::new();
    if std::io::stdin().lock().read_line(&mut line).unwrap_or(0) == 0 {
        return false;
    }
    match line.trim().to_ascii_lowercase().as_str() {
        "" => default,
        answer => answer.starts_with('y'),
    }
}

/// Removes what local mode made, before the rest of the app is removed. The downloaded server goes (in a terminal: after a
/// question); the user's projects only when they say so. Returns what to add to the message.
pub fn uninstall(base: &Path, browser_dir: Option<PathBuf>) -> Result<String, String> {
    if base.join(LOCK).exists() && lock(base)?.is_none() {
        return Err("Close Clad first.".into());
    }
    let terminal = std::io::stdin().is_terminal() || paths::test_env("CLAD_DESKTOP_TEST_TTY").is_some();
    let (runtime, data) = (base.join(runtime::DIR), paths::share()?.join("clad"));
    let drop_runtime = runtime.is_dir() && (!terminal || confirm("Remove the downloaded local Clad too?", true));
    let drop_data = data.is_dir() && terminal && confirm("Delete your local projects too?", false);
    let failed = |path: &Path, e: std::io::Error| format!("Cannot remove {}: {e}", path.display());
    if let Some(profile) = browser_dir.map(|d| d.join(prefs::LOCAL)).filter(|p| p.exists()) {
        fs::remove_dir_all(&profile)
            .map_err(|_| "Could not delete the profile. Close all Clad windows and try again.")?;
    }
    if drop_runtime {
        fs::remove_dir_all(&runtime).map_err(|e| failed(&runtime, e))?;
    }
    if drop_data {
        fs::remove_dir_all(&data).map_err(|e| failed(&data, e))?;
    }
    for name in [
        MODE,
        LOCK,
        CONTROL,
        SWITCHING,
        server::LOG,
        server::READY,
        "gtk-look-local",
    ] {
        let _ = fs::remove_file(base.join(name));
    }
    Ok(if data.is_dir() {
        format!(" Local projects are kept in {}.", data.display())
    } else {
        String::new()
    })
}
