//! The page the window shows until the server is ready, served on 127.0.0.1 under a random path while the launcher runs.
//! Another start of the app asks here for a switch of server (it knows the path from a file only this user can read).
use std::net::{Ipv4Addr, TcpListener};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

use serde_json::json;

use crate::{http, paths};

const PAGE: &str = include_str!("../../local.html");
const ICON: &[u8] = include_bytes!("../../clad.png");
/// the longest a request for the state is held before it is answered with no news
const HOLD: Duration = Duration::from_secs(3);
/// the browser may need a while to show the window
const FIRST_POLL: Duration = Duration::from_secs(60);

#[derive(Clone, PartialEq)]
pub enum View {
    Choose,
    Wait {
        text: &'static str,
        percent: Option<u32>,
    },
    Error {
        text: String,
        button: &'static str,
    },
    /// the server is ready: go there (the link logs in once, so it is told once)
    Go(String),
    Close,
}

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

#[derive(Clone, Copy)]
pub enum Choice {
    Local,
    Web,
    Retry,
}

struct State {
    /// counts the changes, so that the page's request can be held until there is one
    rev: u64,
    view: View,
    choice: Option<Choice>,
    /// another start of the app asked for the chooser
    switch: bool,
    /// the page has been told where to go, or to close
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
}

pub struct Shell {
    inner: Arc<Inner>,
    url: String,
    gone: Option<Duration>,
}

impl Shell {
    pub fn start(view: View) -> Result<Shell, String> {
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
                switch: false,
                delivered: false,
                since: Instant::now(),
                polled: None,
            }),
            changed: Condvar::new(),
            host,
            path,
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
    pub fn take_switch(&self) -> bool {
        std::mem::take(&mut self.inner.state.lock().unwrap().switch)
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
                View::Choose => json!({"state": "choose"}),
                View::Wait { text, percent } => json!({"state": "wait", "text": text, "percent": percent}),
                View::Error { text, button } => json!({"state": "error", "text": text, "button": button}),
                View::Go(url) if !s.delivered => json!({"state": "go", "url": url}),
                View::Go(_) => json!({"state": "gone"}),
                View::Close => json!({"state": "close"}),
            };
            body["rev"] = s.rev.into();
            s.delivered |= matches!(s.view, View::Go(_) | View::Close);
            ("200 OK", "application/json", body.to_string().into())
        }
        ("POST", "local" | "web" | "retry" | "switch") => {
            if origin != [format!("http://{}", inner.host)] {
                return refuse("403 Forbidden");
            }
            let mut s = inner.state.lock().unwrap();
            s.switch |= what == "switch";
            s.choice = match (what, &s.view) {
                ("local", View::Choose) => Some(Choice::Local),
                ("web", View::Choose) => Some(Choice::Web),
                ("retry", View::Error { .. }) => Some(Choice::Retry),
                _ => s.choice,
            };
            inner.changed.notify_all();
            ("204 No Content", TEXT, Vec::new())
        }
        _ => refuse("404 Not Found"),
    }
}
