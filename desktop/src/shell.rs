//! The launcher's own page: the chooser, and what the window shows on its way to a server. Served on 127.0.0.1 under a
//! random path while the launcher runs. Clad's Settings page is handed the path, and sends the window here to switch in
//! place; another site's page cannot read anything from it (no CORS, the Host is checked, and a change needs a POST from
//! this page itself). Another start of the app asks here too (it knows the path from a file only this user can read).
use std::net::{Ipv4Addr, TcpListener};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

use serde_json::{Value, json};

use crate::servers::{self, Servers};
use crate::{http, paths};

const PAGE: &str = include_str!("../chooser.html");
const ICON: &[u8] = include_bytes!("../clad.png");
/// This computer can run a Clad of its own.
pub const LOCAL: bool = cfg!(all(target_os = "linux", target_arch = "x86_64"));
/// the longest a request for the state is held before it is answered with no news
const HOLD: Duration = Duration::from_secs(3);
/// the browser may need a while to show the window
const FIRST_POLL: Duration = Duration::from_secs(60);

// (parts of it are for local mode only)
#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
#[derive(Clone, PartialEq)]
pub enum View {
    /// the list; the text says why it is shown, if something failed
    Choose(String),
    Wait {
        text: &'static str,
        percent: Option<u32>,
    },
    Error {
        text: String,
        button: &'static str,
    },
    /// the server is ready: go there (a local server's link logs in once, so it is told once)
    Go(String),
}

// (parts of it are for local mode only)
#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
impl View {
    pub fn wait(text: &'static str) -> View {
        View::Wait { text, percent: None }
    }

    pub fn error(text: &str, button: &'static str) -> View {
        View::Error {
            text: text.to_string(),
            button,
        }
    }
}

pub enum Choice {
    Local,
    /// a saved server's origin
    Server(String),
    Retry,
    /// Settings' Update button; the server (or "local") to come back to
    Update(String),
    /// the page has handed over the address an earlier app had saved
    Migrated,
    /// the window came here for the list
    Chooser,
}

struct State {
    /// counts the changes, so that the page's request can be held until there is one
    rev: u64,
    view: View,
    choice: Option<Choice>,
    /// another start of the app asked for the chooser (None inside), or for a saved server
    switch: Option<Option<String>>,
    /// the page may hand over an earlier app's address, once
    migrate: bool,
    /// the page has been told where to go
    delivered: bool,
    /// since the current page was expected
    since: Instant,
    polled: Option<Instant>,
}

struct Inner {
    state: Mutex<State>,
    changed: Condvar,
    host: String,
    path: String,
    /// where the server list is
    base: PathBuf,
    /// one change of the list at a time
    list: Mutex<()>,
}

pub struct Shell {
    inner: Arc<Inner>,
    url: String,
    gone: Option<Duration>,
}

// (parts of it are for local mode only)
#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
impl Shell {
    pub fn start(view: View, base: &Path) -> Result<Shell, String> {
        let failed = |e: std::io::Error| format!("could not open a local port: {e}");
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).map_err(failed)?;
        let host = format!("127.0.0.1:{}", listener.local_addr().map_err(failed)?.port());
        let path = format!("/{}/", http::token().ok_or("no random numbers")?);
        let url = format!("http://{host}{path}");
        let inner = Arc::new(Inner {
            state: Mutex::new(State {
                rev: 1,
                view,
                choice: None,
                switch: None,
                migrate: false,
                delivered: false,
                since: Instant::now(),
                polled: None,
            }),
            changed: Condvar::new(),
            host,
            path,
            base: base.to_path_buf(),
            list: Mutex::new(()),
        });
        let shared = inner.clone();
        std::thread::spawn(move || {
            for stream in listener.incoming().flatten() {
                let inner = shared.clone();
                std::thread::spawn(move || http::answer(stream, |m, t, h, o| route(&inner, m, t, h, o)));
            }
        });
        let gone = paths::test_env("CLAD_DESKTOP_TEST_GONE_MS")
            .and_then(|v| v.to_str()?.parse().ok())
            .map(Duration::from_millis);
        Ok(Shell { inner, url, gone })
    }

    pub fn url(&self) -> &str {
        &self.url
    }

    pub fn show(&self, view: View) {
        let mut s = self.inner.state.lock().unwrap();
        if s.view == view {
            return;
        }
        // the page had gone on to the server: the one shown now is a new window's
        if s.delivered {
            (s.delivered, s.polled, s.since) = (false, None, Instant::now());
        }
        (s.view, s.choice, s.rev) = (view, None, s.rev + 1);
        self.inner.changed.notify_all();
    }

    /// The next page to hand over an earlier app's address is listened to.
    pub fn expect_migration(&self) {
        self.inner.state.lock().unwrap().migrate = true;
    }

    /// The button pressed, waiting up to `for_at_most`.
    pub fn take_choice(&self, for_at_most: Duration) -> Option<Choice> {
        let s = self.inner.state.lock().unwrap();
        let (mut s, _) = self
            .inner
            .changed
            .wait_timeout_while(s, for_at_most, |s| s.choice.is_none())
            .unwrap();
        s.choice.take()
    }

    /// Was a switch asked for since the last time?
    pub fn take_switch(&self) -> Option<Option<String>> {
        self.inner.state.lock().unwrap().switch.take()
    }

    pub fn delivered(&self) -> bool {
        self.inner.state.lock().unwrap().delivered
    }

    /// Has the page asked at all?
    pub fn seen(&self) -> bool {
        let s = self.inner.state.lock().unwrap();
        s.polled.is_some() || s.delivered
    }

    /// The page should be asking and is not.
    pub fn silent(&self) -> bool {
        let s = self.inner.state.lock().unwrap();
        if s.delivered {
            return false;
        }
        match s.polled {
            Some(at) => at.elapsed() > self.gone.unwrap_or(Duration::from_secs(15)),
            None => s.since.elapsed() > self.gone.map_or(FIRST_POLL, |g| g.max(Duration::from_secs(5))),
        }
    }
}

/// Only with the token in the path and our own Host header; a change only by POST from our own page.
fn route(inner: &Inner, method: &str, target: &str, host: &[String], origin: &[String]) -> http::Reply {
    const TEXT: &str = "text/plain";
    let refuse = |status| (status, TEXT, Vec::new());
    let Some(what) = target.strip_prefix(&inner.path) else {
        return refuse("404 Not Found");
    };
    if host != [inner.host.as_str()] {
        return refuse("403 Forbidden");
    }
    let (what, query) = what.split_once('?').unwrap_or((what, ""));
    match (method, what) {
        ("GET", "") => ("200 OK", "text/html; charset=utf-8", PAGE.into()),
        ("GET", "icon.png") => ("200 OK", "image/png", ICON.into()),
        ("GET", "state") => {
            let seen: u64 = query.strip_prefix("seen=").and_then(|v| v.parse().ok()).unwrap_or(0);
            let mut s = inner.state.lock().unwrap();
            s.polled = Some(Instant::now());
            let (mut s, _) = inner.changed.wait_timeout_while(s, HOLD, |s| s.rev == seen).unwrap();
            s.polled = Some(Instant::now());
            let mut body = match &s.view {
                View::Choose(note) => choose(&inner.base, note),
                View::Wait { text, percent } => json!({"state": "wait", "text": text, "percent": percent}),
                View::Error { text, button } => json!({"state": "error", "text": text, "button": button}),
                View::Go(url) if !s.delivered => json!({"state": "go", "url": url}),
                View::Go(_) => json!({"state": "gone"}),
            };
            body["rev"] = s.rev.into();
            s.delivered |= matches!(s.view, View::Go(_));
            ("200 OK", "application/json", body.to_string().into())
        }
        ("POST", "local" | "open" | "add" | "rename" | "remove" | "migrate" | "retry" | "switch" | "to" | "update") => {
            if origin != [format!("http://{}", inner.host)] {
                return refuse("403 Forbidden");
            }
            match change(inner, what, query) {
                Ok(()) => ("204 No Content", TEXT, Vec::new()),
                Err(error) => ("200 OK", "application/json", json!({"error": error}).to_string().into()),
            }
        }
        _ => refuse("404 Not Found"),
    }
}

fn choose(base: &Path, note: &str) -> Value {
    let list = Servers::load(base).unwrap_or_default().list;
    let list: Vec<Value> = list.iter().map(|s| json!({"name": s.title(), "url": s.url})).collect();
    json!({"state": "choose", "local": LOCAL, "note": note, "servers": list})
}

/// A button of the page. Err: a short text for it.
fn change(inner: &Inner, what: &str, query: &str) -> Result<(), String> {
    let get = |name: &str| {
        let pairs = query.split('&').filter_map(|p| p.split_once('='));
        let found = pairs.into_iter().find(|p| p.0 == name);
        found.map(|p| decode(p.1)).unwrap_or_default()
    };
    let url = get("url");
    // asked before anything is locked: it may take a while
    let added = match what {
        "add" => {
            let origins = servers::origins(&get("address"))?;
            Some(servers::probe(origins).ok_or("Can't reach Clad there.")?)
        }
        _ => None,
    };
    let _one = inner.list.lock().unwrap();
    let mut list = Servers::load(&inner.base).unwrap_or_default();
    let mut changed = false;
    match (what, added) {
        ("add", Some(origin)) => list.add(&origin, &get("name"))?,
        ("rename", _) => list.rename(&url, &get("name")),
        ("remove", _) => list.remove(&url),
        _ => {}
    }
    if matches!(what, "add" | "rename" | "remove") {
        list.save(&inner.base)?;
        changed = true;
    }
    let mut s = inner.state.lock().unwrap();
    let choosing = matches!(s.view, View::Choose(_));
    match what {
        "switch" => s.switch = Some(Some(url).filter(|u| !u.is_empty())),
        // the window itself came: from a server's Settings page, or for the list
        "to" => {
            let choice = match url.as_str() {
                servers::LOCAL if LOCAL => Choice::Local,
                _ if list.get(&url).is_some() => Choice::Server(url),
                _ => Choice::Chooser,
            };
            arrived(&mut s, choice, "Connecting");
        }
        "update" => arrived(&mut s, Choice::Update(url), "Updating…"),
        "local" if choosing && LOCAL => s.choice = Some(Choice::Local),
        "open" if choosing && list.get(&url).is_some() => s.choice = Some(Choice::Server(url)),
        "retry" if matches!(s.view, View::Error { .. }) => s.choice = Some(Choice::Retry),
        "migrate" if s.migrate => {
            s.migrate = false;
            if Servers::load(&inner.base).is_none() {
                if let Some(origin) = servers::origin_of(&url) {
                    list.add(&origin, "")?;
                    list.last = origin;
                }
                list.save(&inner.base)?;
            }
            s.choice = Some(Choice::Migrated);
            changed = true;
        }
        _ => {}
    }
    if changed {
        // the page's held request is answered with the new list
        s.rev += 1;
        if let View::Choose(note) = &mut s.view {
            note.clear();
        }
    }
    inner.changed.notify_all();
    Ok(())
}

/// The window came from a server's page.
fn arrived(s: &mut State, choice: Choice, text: &'static str) {
    s.choice = Some(choice);
    // (what was last told belongs to the page it left)
    (s.view, s.rev) = (View::wait(text), s.rev + 1);
    (s.delivered, s.polled, s.since) = (false, None, Instant::now());
}

/// encodeURIComponent undone.
pub fn decode(text: &str) -> String {
    let mut bytes = Vec::with_capacity(text.len());
    let mut rest = text.as_bytes();
    while let [first, tail @ ..] = rest {
        let hex = tail.get(..2).and_then(|h| std::str::from_utf8(h).ok());
        match hex.and_then(|h| u8::from_str_radix(h, 16).ok()) {
            Some(byte) if *first == b'%' => {
                bytes.push(byte);
                rest = &tail[2..];
            }
            _ => {
                bytes.push(*first);
                rest = tail;
            }
        }
    }
    String::from_utf8_lossy(&bytes).into_owned()
}
