//! The saved Web servers of the chooser (contract 46): `servers.json` next to the program, the address normalising and the
//! `/healthz` check. Apps before 1.1.1 keep their one address in the connect page's own storage; that is still written
//! (connect.html), and the chooser takes it over once (shell.rs, "migrate").
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::net::{Ipv4Addr, Ipv6Addr};
#[cfg(unix)]
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;
use std::sync::mpsc;
use std::time::Duration;

use serde_json::{Value, json};

pub const FILE: &str = "servers.json";
pub const MAX: usize = 20;
/// Where a link and the handed over list say "This PC".
pub const LOCAL: &str = "local";
const NAME_MAX: usize = 40;
/// Clad's port, for an address that names none.
const PORT: u16 = 8801;
const TIMEOUT: Duration = Duration::from_secs(5);

pub const BAD_ADDRESS: &str = "That is not an address.";

#[derive(Clone, PartialEq, Debug)]
pub struct Server {
    /// what the user typed; empty: the host
    pub name: String,
    /// the origin, as the browser writes it
    pub url: String,
}

impl Server {
    pub fn title(&self) -> &str {
        if self.name.is_empty() {
            host(&self.url)
        } else {
            &self.name
        }
    }
}

#[derive(Default, PartialEq, Debug)]
pub struct Servers {
    pub list: Vec<Server>,
    /// the origin that was opened last
    pub last: String,
}

impl Servers {
    /// None: there is no list yet (a new user, or one of an earlier app).
    pub fn load(base: &Path) -> Option<Servers> {
        let text = fs::read(base.join(FILE)).ok()?;
        let all: Value = serde_json::from_slice(&text).unwrap_or_default();
        let mut servers = Servers::default();
        for entry in all["servers"].as_array().into_iter().flatten() {
            if let Some(url) = entry["url"].as_str().and_then(origin_of) {
                let _ = servers.add(&url, entry["name"].as_str().unwrap_or(""));
            }
        }
        servers.last = all["last"].as_str().unwrap_or("").to_string();
        Some(servers)
    }

    /// In one step, readable for this user only.
    pub fn save(&self, base: &Path) -> Result<(), String> {
        let list: Vec<Value> = self
            .list
            .iter()
            .map(|s| json!({"name": s.name, "url": s.url}))
            .collect();
        let text = json!({"servers": list, "last": self.last}).to_string();
        let temp = base.join(format!("{FILE}.{}", std::process::id()));
        let mut options = OpenOptions::new();
        options.write(true).create(true).truncate(true);
        #[cfg(unix)]
        options.mode(0o600);
        fs::create_dir_all(base)
            .and_then(|()| options.open(&temp))
            .and_then(|mut f| f.write_all(text.as_bytes()))
            .and_then(|()| fs::rename(&temp, base.join(FILE)))
            .map_err(|e| {
                let _ = fs::remove_file(&temp);
                format!("Cannot save the server list: {e}")
            })
    }

    pub fn get(&self, url: &str) -> Option<&Server> {
        self.list.iter().find(|s| s.url == url)
    }

    pub fn last(&self) -> Option<&Server> {
        self.get(&self.last)
    }

    /// Adds `url` (an origin). The same address again is one entry; a name given now replaces its name.
    pub fn add(&mut self, url: &str, name: &str) -> Result<(), String> {
        let name = clean(name);
        if let Some(known) = self.list.iter_mut().find(|s| s.url == url) {
            if !name.is_empty() {
                known.name = name;
            }
        } else if self.list.len() >= MAX {
            return Err(format!("No more than {MAX} servers."));
        } else {
            self.list.push(Server { name, url: url.into() });
        }
        Ok(())
    }

    /// An empty name: the host again.
    pub fn rename(&mut self, url: &str, name: &str) {
        if let Some(known) = self.list.iter_mut().find(|s| s.url == url) {
            known.name = clean(name);
        }
    }

    pub fn remove(&mut self, url: &str) {
        self.list.retain(|s| s.url != url);
        if self.last == url {
            self.last.clear();
        }
    }
}

/// The list for the Settings page of the window that shows `on` (an origin, or LOCAL), as JSON. `door`: the address of the
/// launcher's page, where the window goes to switch, and to update (`update`: only when a newer release is known).
pub fn handover(base: &Path, on: &str, door: Option<&str>) -> String {
    let list = Servers::load(base).unwrap_or_default().list;
    let list: Vec<Value> = list.iter().map(|s| json!({"name": s.title(), "url": s.url})).collect();
    // (source: this app knows the clad-desktop://source link)
    let mut all = json!({"local": crate::shell::LOCAL, "on": on, "servers": list, "source": true});
    if let Some(door) = door {
        all["door"] = door.into();
    }
    if let Some(version) = crate::update::known() {
        all["update"] = version.to_string().into();
    }
    all.to_string()
}

fn clean(name: &str) -> String {
    let name: String = name.chars().filter(|c| !c.is_control()).collect();
    let name: String = name.trim().chars().take(NAME_MAX).collect();
    name.trim_end().to_string()
}

/// The host of an origin, without the port.
pub fn host(url: &str) -> &str {
    let rest = url.split_once("://").map_or(url, |r| r.1);
    match rest.rfind(':') {
        Some(at) if !rest[at..].contains(']') => &rest[..at],
        _ => rest,
    }
}

/// An address that already says its scheme, as its origin.
pub fn origin_of(text: &str) -> Option<String> {
    let (scheme, _) = text.split_once("://")?;
    if !scheme.eq_ignore_ascii_case("http") && !scheme.eq_ignore_ascii_case("https") {
        return None;
    }
    origins(text).ok()?.pop()
}

/// What was typed, as the origins it may mean, the most likely first (the rules of connect.html).
pub fn origins(text: &str) -> Result<Vec<String>, String> {
    let bad = || BAD_ADDRESS.to_string();
    let s = text.trim();
    if s.is_empty() || s.contains(|c: char| c.is_whitespace() || c.is_control() || c == '\\') {
        return Err(bad());
    }
    if let Some((scheme, rest)) = s.split_once("://") {
        let scheme = scheme.to_ascii_lowercase();
        if scheme != "http" && scheme != "https" {
            return Err("Only http and https addresses work.".into());
        }
        let authority = rest.split(['/', '?', '#']).next().unwrap_or("");
        let (host, port) = split(authority).ok_or_else(bad)?;
        return Ok(vec![origin(&scheme, &host, port)]);
    }
    let v = s.strip_suffix('/').unwrap_or(s);
    // bare IPv6, without brackets and port
    let (host, port) = if !v.starts_with('[') && v.matches(':').count() > 1 {
        (v6(v).ok_or_else(bad)?, None)
    } else {
        split(v).ok_or_else(bad)?
    };
    Ok(match port {
        Some(port) => vec![origin("http", &host, Some(port)), origin("https", &host, Some(port))],
        None => [("http", PORT), ("https", 443), ("https", PORT), ("http", 80)]
            .into_iter()
            .map(|(scheme, port)| origin(scheme, &host, Some(port)))
            .collect(),
    })
}

fn origin(scheme: &str, host: &str, port: Option<u16>) -> String {
    let usual = if scheme == "http" { 80 } else { 443 };
    match port {
        Some(port) if port != usual => format!("{scheme}://{host}:{port}"),
        _ => format!("{scheme}://{host}"),
    }
}

fn v6(text: &str) -> Option<String> {
    Some(format!("[{}]", text.parse::<Ipv6Addr>().ok()?))
}

/// "host", "host:port" or "[v6]:port" -> the host as the browser writes it, and the port.
fn split(authority: &str) -> Option<(String, Option<u16>)> {
    let (host, port) = if let Some(rest) = authority.strip_prefix('[') {
        let (inner, after) = rest.split_once(']')?;
        let port = match after {
            "" => None,
            _ => Some(after.strip_prefix(':')?),
        };
        (v6(inner)?, port)
    } else {
        let (host, port) = match authority.split_once(':') {
            Some((host, port)) => (host, Some(port)),
            None => (authority, None),
        };
        (name_or_v4(host)?, port)
    };
    let port = match port {
        Some(p) if p.bytes().all(|b| b.is_ascii_digit()) => Some(p.parse::<u16>().ok().filter(|&p| p > 0)?),
        Some(_) => return None,
        None => None,
    };
    Some((host, port))
}

fn name_or_v4(host: &str) -> Option<String> {
    let host = host.strip_suffix('.').unwrap_or(host).to_ascii_lowercase();
    let labels: Vec<&str> = host.split('.').collect();
    let fine = |l: &&str| {
        !l.is_empty()
            && !l.starts_with('-')
            && !l.ends_with('-')
            && l.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
    };
    if !labels.iter().all(fine) {
        return None;
    }
    // looks like IPv4: it has to be one
    if labels.last().is_some_and(|l| l.bytes().all(|b| b.is_ascii_digit())) {
        host.parse::<Ipv4Addr>().ok()?;
    }
    Some(host)
}

/// Is Clad there? Its `/healthz` says so. Nothing but that one request is sent, so the certificate is not checked: the
/// browser does that when the server is opened (and may know a certificate this program does not).
fn healthy(origin: &str) -> bool {
    let tls = ureq::tls::TlsConfig::builder().disable_verification(true).build();
    let agent: ureq::Agent = ureq::Agent::config_builder()
        .timeout_global(Some(TIMEOUT))
        .max_redirects(0)
        .tls_config(tls)
        .build()
        .into();
    let ask = || -> Option<bool> {
        let mut reply = agent.get(format!("{origin}/healthz")).call().ok()?;
        let body = reply.body_mut().with_config().limit(4096).read_to_vec().ok()?;
        Some(serde_json::from_slice::<Value>(&body).ok()?["ok"] == true)
    };
    ask() == Some(true)
}

/// The first of `origins`, in their order, where Clad answers. All are asked at once.
pub fn probe(origins: Vec<String>) -> Option<String> {
    let answers: Vec<_> = origins
        .into_iter()
        .map(|origin| {
            let (tell, answer) = mpsc::channel();
            std::thread::spawn(move || {
                let _ = tell.send(healthy(&origin).then_some(origin));
            });
            answer
        })
        .collect();
    answers.into_iter().find_map(|a| a.recv().ok().flatten())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp(name: &str) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!("clad-servers-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        dir
    }

    #[test]
    fn addresses_are_normalised() {
        for (typed, want) in [
            ("HTTP://Clad-PC.:80/", "http://clad-pc"),
            (" https://clad.example:443/x?y#z ", "https://clad.example"),
            ("http://192.168.1.20:8801/", "http://192.168.1.20:8801"),
            ("http://[0:0:0:0:0:0:0:1]:8801", "http://[::1]:8801"),
        ] {
            assert_eq!(origins(typed).unwrap(), [want], "{typed}");
        }
        assert_eq!(
            origins("Clad-PC").unwrap(),
            [
                "http://clad-pc:8801",
                "https://clad-pc",
                "https://clad-pc:8801",
                "http://clad-pc"
            ]
        );
        assert_eq!(
            origins("10.0.0.2:81/").unwrap(),
            ["http://10.0.0.2:81", "https://10.0.0.2:81"]
        );
        assert_eq!(origins("fd00::1").unwrap()[0], "http://[fd00::1]:8801");
        for typed in [
            "",
            "a b",
            "ftp://x",
            "http://",
            "http://u:p@host",
            "host:0",
            "host:70000",
            "host:x",
            "1.2.3",
            "999.1.1.1",
            "-x.local",
            "a..b",
            "[zz]",
            "host/path",
        ] {
            assert!(origins(typed).is_err(), "{typed}");
        }
        assert_eq!(origin_of("javascript://x"), None);
        assert_eq!(origin_of("host"), None);
        assert_eq!(host("http://[::1]:8801"), "[::1]");
        assert_eq!(host("https://clad.example"), "clad.example");
    }

    #[test]
    fn servers_are_added_merged_renamed_and_removed() {
        let dir = temp("list");
        assert_eq!(Servers::load(&dir), None);
        let mut s = Servers::default();
        s.add("http://a:8801", "").unwrap();
        s.add("http://b", "  Work\n shop  ").unwrap();
        assert_eq!((s.list[0].title(), s.list[1].title()), ("a", "Work shop"));
        // the same address is one entry; only a new name changes it
        s.add("http://a:8801", "").unwrap();
        s.add("http://b", "").unwrap();
        s.add("http://a:8801", "Attic").unwrap();
        assert_eq!(s.list.len(), 2);
        assert_eq!((s.list[0].title(), s.list[1].title()), ("Attic", "Work shop"));
        s.rename("http://b", "");
        assert_eq!(s.list[1].title(), "b");
        s.rename("http://b", &"x".repeat(100));
        assert_eq!(s.list[1].name.len(), 40);
        s.last = "http://b".into();
        s.save(&dir).unwrap();
        assert_eq!(Servers::load(&dir).unwrap(), s);
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            assert_eq!(
                fs::metadata(dir.join(FILE)).unwrap().permissions().mode() & 0o777,
                0o600
            );
        }
        s.remove("http://b");
        assert_eq!((s.list.len(), s.last.as_str()), (1, ""));
        for i in 0..MAX - 1 {
            s.add(&format!("http://h{i}"), "").unwrap();
        }
        assert!(s.add("http://one-more", "").is_err());
        assert!(s.add("http://h0", "known").is_ok());
        assert_eq!(s.list.len(), MAX);
        // a file written by hand: normalised and merged; a broken one is an empty list
        fs::write(
            dir.join(FILE),
            r#"{"servers":[{"url":"HTTP://A:80/"},{"url":"http://a","name":"n"},{"url":"file:///x"}]}"#,
        )
        .unwrap();
        let read = Servers::load(&dir).unwrap();
        assert_eq!(
            read.list,
            [Server {
                name: "n".into(),
                url: "http://a".into()
            }]
        );
        fs::write(dir.join(FILE), "{").unwrap();
        assert_eq!(Servers::load(&dir), Some(Servers::default()));
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn only_a_clad_that_answers_its_healthz_is_found() {
        use std::io::{BufRead, BufReader};
        use std::net::TcpListener;
        let serve = |body: &'static str, status: &'static str| {
            let listener = TcpListener::bind("127.0.0.1:0").unwrap();
            let url = format!("http://{}", listener.local_addr().unwrap());
            std::thread::spawn(move || {
                for mut stream in listener.incoming().flatten() {
                    let mut reader = BufReader::new(stream.try_clone().unwrap());
                    let mut first = String::new();
                    reader.read_line(&mut first).unwrap();
                    let mut header = String::new();
                    while reader.read_line(&mut header).unwrap_or(0) > 2 {
                        header.clear();
                    }
                    let (status, body) = if first.starts_with("GET /healthz ") {
                        (status, body)
                    } else {
                        ("404 Not Found", "")
                    };
                    let reply = format!(
                        "HTTP/1.1 {status}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                        body.len()
                    );
                    let _ = stream.write_all(reply.as_bytes());
                }
            });
            url
        };
        let up = serve(r#"{"ok":true,"public_url":null}"#, "200 OK");
        let other = serve("<html>a router</html>", "200 OK");
        let broken = serve(r#"{"ok":true}"#, "500 Internal Server Error");
        let down = {
            let listener = TcpListener::bind("127.0.0.1:0").unwrap();
            format!("http://{}", listener.local_addr().unwrap())
        };
        assert_eq!(probe(vec![up.clone()]), Some(up.clone()));
        assert_eq!(probe(vec![down.clone(), other.clone(), up.clone()]), Some(up));
        assert_eq!(probe(vec![down, other, broken]), None);
    }
}
