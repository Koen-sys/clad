//! The launcher: one per user, running while the app's window is open. The window moves between servers in place: Clad's
//! Settings page sends it to the launcher's page (shell.rs), which sends it on once the server is there. This PC's server
//! (local.rs) runs only while the window is on it, or on the list opened from it.
//! Settings' Update button comes here too: after installing, the updated program takes over as the launcher of the same
//! window (`--resume`).
use std::fs::{self, File};
use std::io::{Read, Write};
use std::net::{Ipv4Addr, TcpStream};
#[cfg(unix)]
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::Ordering;
use std::thread;
use std::time::{Duration, Instant};

use crate::browser::{self, Browser};
use crate::chooser::{self, Ask, Mode, STEP, Window};
#[cfg(target_os = "linux")]
use crate::local::{self, runtime, server};
use crate::servers::{self, Server, Servers};
use crate::shell::{self, Choice, Shell, View};
use crate::{paths, popup, update, version};

/// Held while the launcher runs. (The name is from when only local mode stayed.)
pub const LOCK: &str = "local.lock";
/// The running launcher's address (only this user can read it), for another start of the app.
pub const CONTROL: &str = "local-control";

/// The address of the launcher's page, noted for other starts while it is there.
struct Control(PathBuf);

impl Control {
    fn note(base: &Path, url: &str) -> Control {
        let file = base.join(CONTROL);
        let _ = fs::remove_file(&file);
        let mut options = File::options();
        options.write(true).create_new(true);
        #[cfg(unix)]
        options.mode(0o600);
        let _ = options.open(&file).and_then(|mut f| f.write_all(url.as_bytes()));
        Control(file)
    }
}

impl Drop for Control {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.0);
    }
}

fn running_page(base: &Path) -> Option<String> {
    fs::read_to_string(base.join(CONTROL))
        .ok()
        .filter(|url| url.starts_with("http://127.0.0.1:"))
}

/// Asks the launcher that runs to show the chooser, or to open `to` (a saved server's origin, or "local"). False: there is
/// none that can (also: none runs).
pub fn switch_running(base: &Path, to: Option<&str>) -> bool {
    matches!(chooser::held(&base.join(LOCK)), Ok(None)) && ask_running(base, to)
}

fn ask_running(base: &Path, to: Option<&str>) -> bool {
    let post = || -> Option<bool> {
        let url = running_page(base)?;
        let rest = url.strip_prefix("http://127.0.0.1:")?;
        let (port, path) = rest.split_at(rest.find('/')?);
        let mut stream = TcpStream::connect((Ipv4Addr::LOCALHOST, port.parse().ok()?)).ok()?;
        stream.set_read_timeout(Some(Duration::from_secs(10))).ok()?;
        let host = format!("127.0.0.1:{port}");
        // (an origin needs no encoding here)
        let query = to.map(|url| format!("?url={url}")).unwrap_or_default();
        let request = format!("POST {path}switch{query} HTTP/1.1\r\nHost: {host}\r\nOrigin: http://{host}\r\n\r\n");
        stream.write_all(request.as_bytes()).ok()?;
        let mut reply = String::new();
        stream.read_to_string(&mut reply).ok()?;
        Some(reply.starts_with("HTTP/1.1 204"))
    };
    post() == Some(true)
}

/// A link to this computer's server with the app's version and server list, for the Settings page (web/appmark.js). A
/// fragment: it stays through the login's redirect.
#[cfg(target_os = "linux")]
fn marked(url: &str, door: Option<&str>) -> String {
    let list = browser::handover(servers::LOCAL, door)
        .map(|l| format!("&{l}"))
        .unwrap_or_default();
    format!("{url}#appv={}{list}", version::own())
}

/// Opens the window and stays as long as it does. `installed`: this is the installed program, so it also looks for updates.
pub fn run(browser: &Browser, ask: Ask, installed: bool) -> Result<(), String> {
    let base = paths::base()?;
    let Some(lock) = chooser::held(&base.join(LOCK))? else {
        return again(browser, &base, ask, installed);
    };
    thread::scope(|scope| {
        let mut asked = false;
        let at_start = move || {
            if installed && !std::mem::replace(&mut asked, true) {
                scope.spawn(|| popup::at_start(browser));
            }
        };
        let result = Session::run(browser, &base, ask, Box::new(at_start));
        // (the next start is a launcher of its own, also while an update window is still open)
        drop(lock);
        let result = result.map(|updated| {
            if let Some((shell, to)) = updated {
                restart(&base, &shell, &to);
            }
        });
        if chooser::STOP.load(Ordering::Relaxed) {
            std::process::exit(0); // the server is stopped; an update window must not hold this up
        }
        result
    })
}

fn local_mode() -> bool {
    shell::LOCAL && chooser::mode() == Some(Mode::Local)
}

/// The server used last, if that is what a start opens.
fn last_server(base: &Path) -> Option<Server> {
    let last = Servers::load(base).and_then(|s| s.last().cloned());
    last.filter(|_| !shell::LOCAL || chooser::mode() == Some(Mode::Web))
}

/// Starts the updated program as the launcher and sends the window on to its page, which goes to `to`. Call without the
/// launcher's lock. If that cannot be done, the window says so until it is closed.
fn restart(base: &Path, shell: &Shell, to: &str) {
    let started = paths::installed_exe().ok().and_then(|exe| {
        let mut command = Command::new(exe);
        command.arg("--resume").stdin(Stdio::null());
        command.stdout(Stdio::null()).stderr(Stdio::null()).spawn().ok()
    });
    if let Some(mut child) = started {
        let start = Instant::now();
        while start.elapsed() < Duration::from_secs(20) {
            if let Some(page) = running_page(base) {
                shell.show(View::Go(format!("{page}?to={to}")));
                return chooser::settle(shell);
            }
            if !matches!(child.try_wait(), Ok(None)) {
                break;
            }
            thread::sleep(STEP);
        }
    }
    shell.show(View::error("Restart Clad to finish.", ""));
    while !shell.silent() && !chooser::STOP.load(Ordering::Relaxed) {
        thread::sleep(STEP);
    }
}

/// A launcher runs already: one more window of what was used last, or, when the chooser was asked for, that one shows it.
fn again(browser: &Browser, base: &Path, ask: Ask, installed: bool) -> Result<(), String> {
    if ask == Ask::Resume {
        return Ok(()); // the window goes to that one
    }
    if ask == Ask::Switch {
        // (one that is just starting or ending does not answer: nothing to do)
        ask_running(base, None);
        return Ok(());
    }
    let page = running_page(base);
    #[cfg(target_os = "linux")]
    if local_mode() {
        if let Some(url) = server::running(base) {
            return browser.open_go(&marked(&url, page.as_deref())).map(drop);
        }
        let shell = Shell::start(View::error("Clad is already starting.", ""), base)?;
        browser.open_go(shell.url())?;
        chooser::settle(&shell);
        return Ok(());
    }
    match last_server(base) {
        Some(server) => {
            browser.open_server(&server, page.as_deref())?;
            if installed {
                popup::at_start(browser);
            }
        }
        None => {
            if let Some(page) = page {
                browser.open_go(&page)?;
            }
        }
    }
    Ok(())
}

struct Session<'a> {
    browser: &'a Browser,
    base: &'a Path,
    shell: Shell,
    window: Window,
    /// looks for an update, once
    at_start: Box<dyn FnMut() + 'a>,
    /// where "Back" goes, after an update that failed
    back: Option<String>,
    #[cfg(target_os = "linux")]
    server: Option<server::Server>,
    /// read at the start: an update replaces the program file while this one runs
    #[cfg(target_os = "linux")]
    own: semver::Version,
}

impl<'a> Session<'a> {
    /// Ok(Some): an update was installed; the new program is to go on there, with this page still up.
    fn run(
        browser: &'a Browser,
        base: &'a Path,
        ask: Ask,
        mut at_start: Box<dyn FnMut() + 'a>,
    ) -> Result<Option<(Shell, String)>, String> {
        #[cfg(target_os = "linux")]
        let own = semver::Version::parse(&version::own()).map_err(|e| e.to_string())?;
        // a window without a launcher (an earlier app's) makes way for the chooser
        #[cfg(target_os = "linux")]
        if ask == Ask::Switch {
            crate::prefs::end(&browser.dir()?.join(crate::prefs::WEB));
        }
        let local = ask == Ask::No && local_mode();
        let server = if ask == Ask::No && !local {
            last_server(base)
        } else {
            None
        };
        let view = if local || server.is_some() || ask == Ask::Resume {
            View::wait("Starting Clad")
        } else {
            chooser::first_view(browser, base, ask)?
        };
        let shell = Shell::start(view, base)?;
        let _control = Control::note(base, shell.url());
        #[cfg(target_os = "linux")]
        local::catch_signals();
        let window = match &server {
            // straight to the server: the connect page finds it and says if it cannot
            Some(server) => {
                chooser::remember_server(&server.url)?;
                let child = browser.open_server(server, Some(shell.url()))?;
                at_start();
                Window::of(browser, child, false)?
            }
            None if ask == Ask::Resume => Window::adopt(browser)?,
            None => own_page(browser, base, &shell)?,
        };
        let mut session = Session {
            browser,
            base,
            shell,
            window,
            at_start,
            back: None,
            #[cfg(target_os = "linux")]
            server: None,
            #[cfg(target_os = "linux")]
            own,
        };
        if local {
            session.open_local();
        }
        let updated = session.watch(ask)?;
        Ok(updated.map(|to| (session.shell, to)))
    }

    /// Until the window is closed, or an update is installed (Some: where to go on). The server, if one runs, stops when
    /// this returns.
    fn watch(&mut self, mut ask: Ask) -> Result<Option<String>, String> {
        loop {
            // another start of the app: it cannot send the window anywhere, so that one is replaced
            if let Some(to) = self.shell.take_switch() {
                #[cfg(target_os = "linux")]
                {
                    self.server = None;
                }
                ask = Ask::Switch;
                self.replace_window(to)?;
                continue;
            }
            let choice = self.shell.take_choice(STEP * 2);
            let back = if choice.is_some() { self.back.take() } else { None };
            match choice {
                Some(Choice::Local) => self.open_local(),
                Some(Choice::Retry) => match back {
                    Some(to) => self.go_back(&to),
                    None => self.open_local(),
                },
                Some(Choice::Update(to)) => {
                    if let Some(to) = self.update(to) {
                        return Ok(Some(to));
                    }
                }
                Some(Choice::Server(url)) => self.open_server(&url),
                Some(Choice::Chooser) => self.shell.show(View::Choose(String::new())),
                Some(Choice::Migrated) => {
                    let last = Servers::load(self.base).and_then(|s| s.last().cloned());
                    match last.filter(|_| chooser::goes_on(ask)) {
                        Some(server) => self.open_server(&server.url),
                        None => self.shell.show(View::Choose(String::new())),
                    }
                }
                None => {}
            }
            #[cfg(target_os = "linux")]
            if self.server.as_mut().is_some_and(|s| !s.alive()) && !self.window.closed(&self.shell) {
                self.server = None;
                // the window shows a server that is gone: one with the message takes its place
                self.window.end();
                self.shell.show(View::error("Clad stopped.", "Restart"));
                self.window = own_page(self.browser, self.base, &self.shell)?;
            }
            if self.window.closed(&self.shell) {
                return Ok(None);
            }
        }
    }

    fn replace_window(&mut self, to: Option<String>) -> Result<(), String> {
        self.window.end();
        let saved = |url: &str| Servers::load(self.base).and_then(|s| s.get(url).cloned());
        match to {
            Some(to) if to == servers::LOCAL && shell::LOCAL => {
                self.shell.show(View::wait("Starting Clad"));
                self.window = own_page(self.browser, self.base, &self.shell)?;
                self.open_local();
            }
            Some(to) if saved(&to).is_some() => {
                if let Some(server) = saved(&to) {
                    chooser::remember_server(&server.url)?;
                    let child = self.browser.open_server(&server, Some(self.shell.url()))?;
                    self.window = Window::of(self.browser, child, false)?;
                }
            }
            _ => {
                self.shell
                    .show(chooser::first_view(self.browser, self.base, Ask::Switch)?);
                self.window = own_page(self.browser, self.base, &self.shell)?;
            }
        }
        Ok(())
    }

    /// The window, on our page, goes on to a saved server.
    fn open_server(&mut self, url: &str) {
        let Some(server) = Servers::load(self.base).and_then(|s| s.get(url).cloned()) else {
            return self.shell.show(View::Choose(String::new()));
        };
        self.shell.show(View::wait("Connecting"));
        if servers::probe(vec![server.url.clone()]).is_none() {
            let note = format!("Can't reach {}.", server.title());
            return self.shell.show(View::Choose(note));
        }
        #[cfg(target_os = "linux")]
        {
            self.server = None;
        }
        let gone = chooser::remember_server(&server.url).and_then(|()| browser::server_url(&server, self.shell.url()));
        match gone {
            Ok(to) => self.go(to),
            Err(e) => self.shell.show(View::Choose(e)),
        }
    }

    fn go_back(&mut self, to: &str) {
        if to == servers::LOCAL {
            self.open_local();
        } else {
            self.open_server(to);
        }
    }

    /// Settings' Update button, pressed on `from`: installs like the update window does. Some: restart, and go on there.
    fn update(&mut self, from: String) -> Option<String> {
        let here = from == servers::LOCAL && shell::LOCAL;
        if !here && Servers::load(self.base).and_then(|s| s.get(&from).cloned()).is_none() {
            self.shell.show(View::Choose(String::new()));
            return None;
        }
        // nothing to install (any page with the address could send the window here): straight back
        if update::known().is_none() {
            self.go_back(&from);
            return None;
        }
        self.shell.show(View::wait("Updating…"));
        let mut closed = false;
        let (window, shell) = (&mut self.window, &self.shell);
        // (an install is never cut off, also when the window is closed meanwhile)
        let installed = thread::scope(|scope| {
            let install = scope.spawn(update::install);
            while !install.is_finished() {
                closed = closed || window.closed(shell);
                thread::sleep(STEP);
            }
            install.join().unwrap_or_else(|_| Err("it stopped".into()))
        });
        match installed {
            Ok(_) if closed => None,
            Ok(v) if v.to_string() != version::own() => Some(from),
            Ok(_) => {
                // the release is gone again
                let _ = fs::remove_file(self.base.join(update::NOTE));
                self.go_back(&from);
                None
            }
            Err(e) => {
                self.shell.show(View::error(&format!("Update failed: {e}."), "Back"));
                self.back = Some(from);
                None
            }
        }
    }

    fn go(&mut self, to: String) {
        self.shell.show(View::Go(to));
        self.window.fresh = false;
        (self.at_start)();
    }

    #[cfg(not(target_os = "linux"))]
    fn open_local(&mut self) {}

    /// The window, on our page, goes on to this computer's server, which is started for it unless it runs.
    #[cfg(target_os = "linux")]
    fn open_local(&mut self) {
        if !shell::LOCAL {
            return;
        }
        chooser::remember(Mode::Local);
        if let Some(server) = self.server.as_mut()
            && server.alive()
        {
            // (the window was here before: it is logged in)
            let to = marked(&server.url, Some(self.shell.url()));
            return self.go(to);
        }
        self.server = None;
        match self.start_server() {
            Ok(server) => {
                let to = marked(&server.login_url, Some(self.shell.url()));
                self.server = Some(server);
                self.go(to);
            }
            Err(e) => {
                if !self.window.closed(&self.shell) {
                    self.shell.show(View::error(&e, "Retry"));
                }
            }
        }
    }

    #[cfg(target_os = "linux")]
    fn start_server(&mut self) -> Result<server::Server, String> {
        let (shell, window, base) = (&self.shell, &mut self.window, self.base);
        let data = paths::share()?.join("clad");
        shell.show(View::wait("Starting Clad"));
        let (dir, version) = runtime::ensure(base, &self.own, &mut |text, percent| {
            shell.show(View::Wait { text, percent });
            !window.closed(shell)
        })?;
        shell.show(View::wait("Starting Clad"));
        let server = server::Server::start(base, &dir, &version, &data, &mut || window.closed(shell))?;
        runtime::keep_only(base, &dir);
        Ok(server)
    }
}

/// A window on our own page; with an earlier app's address still to take over, it is asked for it.
fn own_page(browser: &Browser, base: &Path, shell: &Shell) -> Result<Window, String> {
    let child = if chooser::must_migrate(browser, base)? {
        shell.expect_migration();
        browser.open_go(&format!("{}?migrate", shell.url()))?
    } else {
        browser.open_go(shell.url())?
    };
    Window::of(browser, child, true)
}
