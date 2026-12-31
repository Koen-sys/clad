//! Local mode (Linux x86_64): a Clad server of this computer's own, started with the app and stopped when its last window
//! is closed. The launcher stays running for that long. Until the server is ready, the window shows a small page served by
//! this program (local.html): the choice Local / Web, the download, errors.
mod runtime;
mod server;

use std::fs::{self, File};
use std::io::{BufRead, IsTerminal, Read, Write};
use std::net::{Ipv4Addr, TcpStream};
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};
use std::sync::atomic::Ordering;
use std::thread;
use std::time::Duration;

use crate::browser::{self, Browser};
use crate::chooser::{self, Ask, Mode, Picked, STEP, Window};
use crate::servers::{self, Servers};
use crate::shell::{Shell, View};
use crate::{paths, popup, prefs, version};

pub const SUPPORTED: bool = crate::shell::LOCAL;

const LOCK: &str = "local.lock";
/// The running launcher's address (only this user can read it), for a switch asked for by another start.
const CONTROL: &str = "local-control";

extern "C" fn on_signal(_: libc::c_int) {
    chooser::STOP.store(true, Ordering::Relaxed);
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

/// Held while this user's local server runs.
fn lock(base: &Path) -> Result<Option<File>, String> {
    chooser::held(&base.join(LOCK))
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

/// Asks the launcher that runs the local server to show the chooser, or to open the saved server `to`. False: there is none
/// that can (also: none runs).
pub fn switch_running(base: &Path, to: Option<&str>) -> bool {
    matches!(lock(base), Ok(None)) && ask_running(base, to)
}

fn ask_running(base: &Path, to: Option<&str>) -> bool {
    let post = || -> Option<bool> {
        let url = fs::read_to_string(base.join(CONTROL)).ok()?;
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

/// A link to the local server with the app's version and server list, for the Settings page (web/appmark.js). A fragment: it
/// stays through the login's redirect.
fn marked(url: &str) -> String {
    let list = browser::handover(servers::LOCAL)
        .map(|l| format!("&{l}"))
        .unwrap_or_default();
    format!("{url}#appv={}{list}", version::own())
}

/// `ask`: show the chooser. `installed`: this is the installed program, so it also looks for updates.
pub fn run(browser: &Browser, ask: Ask, installed: bool) -> Result<(), String> {
    let mut switching = None;
    if ask == Ask::Switch {
        let base = paths::base()?;
        // a server runs: its own launcher stops it and asks
        if switch_running(&base, None) {
            return Ok(());
        }
        switching = chooser::hold_switch(&base)?;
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
        let result = session(browser, ask, switching, at_start);
        if chooser::STOP.load(Ordering::Relaxed) {
            std::process::exit(0); // the server is stopped; an update window must not hold this up
        }
        result
    })
}

/// The chooser that takes over an earlier app's address is a window of the web profile: the local server gets one of its
/// own profile instead.
fn own_window(browser: &Browser, shell: &Shell, window: &mut Window) -> Result<(), String> {
    let web = browser.dir()?.join(prefs::WEB);
    if window.profile == web {
        prefs::end(&web);
        shell.show(View::wait("Starting Clad"));
        *window = Window::open(browser, shell.url())?;
    }
    Ok(())
}

/// `switching`: held while a switch's chooser is open; let go once that is answered.
fn session(browser: &Browser, ask: Ask, switching: Option<File>, mut at_start: impl FnMut()) -> Result<(), String> {
    let base = paths::base()?;
    // already running: one more window of the same server
    if ask == Ask::No
        && lock(&base)?.is_none()
        && let Some(url) = server::running(&base)
    {
        return Window::open(browser, &marked(&url)).map(drop);
    }
    let view = match ask {
        Ask::No => View::wait("Starting Clad"),
        _ => chooser::first_view(browser, &base, ask)?,
    };
    let shell = Shell::start(view, &base)?;
    let mut window = match ask {
        Ask::No => Window::open(browser, shell.url())?,
        _ => Window::chooser(browser, &base, &shell)?,
    };
    if ask != Ask::No {
        match chooser::choose(&shell, &mut window, &base, ask) {
            Picked::Closed => return Ok(()),
            Picked::Server(server) => {
                chooser::open_server(browser, &shell, &mut window, &server, ask == Ask::Switch)?;
                at_start();
                return Ok(());
            }
            Picked::Local => {
                // a window on the other computer's Clad that is still open makes way
                if ask == Ask::Switch {
                    prefs::end(&browser.dir()?.join(prefs::WEB));
                }
                own_window(browser, &shell, &mut window)?;
                chooser::remember(Mode::Local);
            }
        }
    }
    drop(switching);
    let Some(_lock) = lock(&base)? else {
        match server::running(&base) {
            Some(url) => shell.show(View::Go(marked(&url))),
            None => shell.show(View::error("Clad is already starting.", "")),
        }
        chooser::settle(&shell);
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
                if chooser::choice(&shell, &mut window).is_none() {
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
        let mut switch = None;
        while server.alive() && switch.is_none() {
            if window.closed(&shell) {
                server.stop();
                return Ok(());
            }
            switch = shell.take_switch();
            thread::sleep(STEP * 2);
        }
        // stops it, if it still runs
        drop(server);
        if let Some(to) = switch {
            window.end();
            prefs::end(&window.profile);
            // an entry of the Settings page's list: straight there
            if let Some(server) = to.and_then(|url| Servers::load(&base)?.get(&url).cloned()) {
                chooser::remember_server(&server.url)?;
                prefs::end(&browser.dir()?.join(prefs::WEB));
                return browser.open_server(&server);
            }
            shell.show(chooser::first_view(browser, &base, Ask::Switch)?);
            window = Window::chooser(browser, &base, &shell)?;
            match chooser::choose(&shell, &mut window, &base, Ask::Switch) {
                Picked::Server(server) => return chooser::open_server(browser, &shell, &mut window, &server, false),
                Picked::Local => {
                    own_window(browser, &shell, &mut window)?;
                    shell.take_switch(); // asked for again while the question was open
                    continue;
                }
                Picked::Closed => return Ok(()),
            }
        }
        if window.closed(&shell) {
            return Ok(());
        }
        // the window shows a server that is gone: one with the message takes its place
        window.end();
        shell.show(View::error("Clad stopped.", "Restart"));
        window = Window::open(browser, shell.url())?;
        if chooser::choice(&shell, &mut window).is_none() {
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
    for name in [LOCK, CONTROL, server::LOG, server::READY, "gtk-look-local"] {
        let _ = fs::remove_file(base.join(name));
    }
    Ok(if data.is_dir() {
        format!(" Local projects are kept in {}.", data.display())
    } else {
        String::new()
    })
}
