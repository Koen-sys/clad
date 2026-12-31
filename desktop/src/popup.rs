//! The "Clad <new> is available" window: a small page that this program serves itself on 127.0.0.1 and opens as an app window
//! of the same browser (with a profile of its own). Nothing is downloaded or installed unless Update is pressed there.
use std::fs::{self, File};
use std::net::{Ipv4Addr, TcpListener, TcpStream};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use crate::browser::Browser;
use crate::{http, paths, update};

const PAGE: &str = include_str!("../update.html");
const ICON: &[u8] = include_bytes!("../clad.png");
/// when the last check was made that was not to ask
pub const LOOKED: &str = "last-look";
const HOUR: u64 = 60 * 60;
pub(crate) const DAY: u64 = 24 * HOUR;
/// the longest a request for the state is held before it is answered with no news
const HOLD: Duration = Duration::from_secs(3);
/// the browser may need a while to show the window
const FIRST_POLL: Duration = Duration::from_secs(60);
const LIFETIME: Duration = Duration::from_secs(30 * 60);

pub(crate) fn now() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_secs())
}

/// Was the time noted in `file` less than `span` ago? (A time from the future means the clock was changed.)
pub(crate) fn within(file: &std::path::Path, span: u64) -> bool {
    let last: u64 = fs::read_to_string(file)
        .ok()
        .and_then(|s| s.trim().parse().ok())
        .unwrap_or(0);
    (last..last.saturating_add(span)).contains(&now())
}

/// Call after the browser is started. Looks for a newer release at most once an hour (also for Settings' Update button)
/// and asks about it at most once a day.
/// Silent whatever happens: offline, a bad release or a browser that does not open the window never get in the way.
pub fn at_start(browser: &Browser) {
    let Ok(base) = paths::base() else { return };
    // held while the window is open: two starts show one
    let lock = File::options()
        .create(true)
        .truncate(false)
        .write(true)
        .open(base.join("popup.lock"));
    let Ok(lock) = lock else { return };
    if lock.try_lock().is_err() {
        return;
    }
    let (checked, asked) = (base.join("last-check"), base.join("later"));
    // while Later holds, the looks (for the button) are noted apart: they do not put off the next question
    let later = within(&asked, DAY);
    let looked = base.join(LOOKED);
    if within(&checked, HOUR) || (later && within(&looked, HOUR)) {
        return;
    }
    if fs::write(if later { &looked } else { &checked }, now().to_string()).is_err() {
        return;
    }
    let Some(offer) = update::available() else { return };
    if later {
        return;
    }
    let _ = serve(browser, &offer, &asked);
}

struct State {
    /// counts the changes, so that the page's request can be held until there is one
    rev: u64,
    name: &'static str,
    error: String,
    /// Later was pressed
    later: bool,
    /// the page has been told the final state
    delivered: bool,
    polled: Option<Instant>,
}

struct Popup {
    state: Mutex<State>,
    changed: Condvar,
    host: String,
    path: String,
    new: String,
    old: String,
}

impl Popup {
    fn set(&self, name: &'static str, error: String) {
        let mut s = self.state.lock().unwrap();
        (s.name, s.error, s.rev) = (name, error, s.rev + 1);
        self.changed.notify_all();
    }
}

fn serve(browser: &Browser, offer: &update::Offer, asked: &std::path::Path) -> Option<()> {
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).ok()?;
    listener.set_nonblocking(true).ok()?;
    let host = format!("127.0.0.1:{}", listener.local_addr().ok()?.port());
    let popup = Arc::new(Popup {
        state: Mutex::new(State {
            rev: 1,
            name: "ask",
            error: String::new(),
            later: false,
            delivered: false,
            polled: None,
        }),
        changed: Condvar::new(),
        path: format!("/{}/", http::token()?),
        new: offer.new.to_string(),
        old: offer.old.to_string(),
        host,
    });
    browser
        .show_popup(&format!("http://{}{}", popup.host, popup.path))
        .ok()?;
    // from the moment it is shown: however it ends, ask again a day later at the earliest
    let _ = fs::write(asked, now().to_string());

    let gone = paths::test_env("CLAD_DESKTOP_TEST_GONE_MS")
        .and_then(|v| v.to_str()?.parse().ok())
        .map(Duration::from_millis);
    let started = Instant::now();
    let mut install: Option<std::thread::JoinHandle<()>> = None;
    loop {
        match listener.accept() {
            Ok((stream, _)) => {
                let popup = popup.clone();
                std::thread::spawn(move || answer(&popup, stream));
                continue;
            }
            Err(_) => std::thread::sleep(Duration::from_millis(30)),
        }
        let mut s = popup.state.lock().unwrap();
        let working = install.as_ref().is_some_and(|t| !t.is_finished());
        // Update was pressed (answer() has set the state)
        if s.name == "working" && !working {
            let popup = popup.clone();
            install = Some(std::thread::spawn(move || match update::install() {
                Ok(_) => popup.set("done", String::new()),
                Err(e) => popup.set("error", format!("Update failed: {e}.")),
            }));
            continue;
        }
        if working {
            s.polled = s.polled.map(|_| Instant::now()); // an install is never cut off
            continue;
        }
        let silent = match s.polled {
            Some(at) => at.elapsed() > gone.unwrap_or(Duration::from_secs(15)),
            None => started.elapsed() > gone.unwrap_or(FIRST_POLL),
        };
        if s.later || s.delivered || silent || started.elapsed() > LIFETIME {
            break;
        }
    }
    // let the last answer get out
    std::thread::sleep(Duration::from_millis(200));
    Some(())
}

fn json(s: &str) -> String {
    let mut out = String::from("\"");
    for c in s.chars() {
        match c {
            '"' | '\\' => out.extend(['\\', c]),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

/// One request. Only with the token in the path and our own Host header; a change only by POST from our own page.
fn answer(popup: &Popup, stream: TcpStream) -> Option<()> {
    http::answer(stream, |method, target, host, origin| {
        route(popup, method, target, host, origin)
    })
}

fn route(popup: &Popup, method: &str, target: &str, host: &[String], origin: &[String]) -> http::Reply {
    const TEXT: &str = "text/plain";
    let refuse = |status| (status, TEXT, Vec::new());
    let Some(what) = target.strip_prefix(&popup.path) else {
        return refuse("404 Not Found");
    };
    if host != [popup.host.as_str()] {
        return refuse("403 Forbidden");
    }
    let (what, query) = what.split_once('?').unwrap_or((what, ""));
    match (method, what) {
        ("GET", "") => ("200 OK", "text/html; charset=utf-8", PAGE.into()),
        ("GET", "icon.png") => ("200 OK", "image/png", ICON.into()),
        ("GET", "state") => {
            let seen: u64 = query.strip_prefix("seen=").and_then(|v| v.parse().ok()).unwrap_or(0);
            let mut s = popup.state.lock().unwrap();
            s.polled = Some(Instant::now());
            let (mut s, _) = popup.changed.wait_timeout_while(s, HOLD, |s| s.rev == seen).unwrap();
            s.polled = Some(Instant::now());
            s.delivered |= s.name == "done";
            let body = format!(
                "{{\"rev\":{},\"state\":{},\"new\":{},\"old\":{},\"error\":{}}}",
                s.rev,
                json(s.name),
                json(&popup.new),
                json(&popup.old),
                json(&s.error)
            );
            ("200 OK", "application/json", body.into())
        }
        ("POST", "update" | "later") => {
            if origin != [format!("http://{}", popup.host)] {
                return refuse("403 Forbidden");
            }
            let mut s = popup.state.lock().unwrap();
            if what == "later" {
                s.later = s.name != "working";
            } else if matches!(s.name, "ask" | "error") {
                (s.name, s.rev) = ("working", s.rev + 1);
                popup.changed.notify_all();
            }
            ("204 No Content", TEXT, Vec::new())
        }
        _ => refuse("404 Not Found"),
    }
}
