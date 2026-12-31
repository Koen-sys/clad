//! Local mode: the chooser, the download of the server, its start and stop. A fake release server, a fake bundle (a tiny
//! `clad-local` script) and a fake browser whose window is "open" while a file exists.
#![cfg(all(target_os = "linux", target_arch = "x86_64"))]
mod common;

use std::io::{Read, Write};
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use common::*;
use ring::signature::{Ed25519KeyPair, KeyPair};

const SERVER: &str = r#"#!/bin/sh
# serve --data DIR --port 0 --ready-file FILE
data=$3 ready=$7
echo "$* url=$CLAD_PACK_URL key=$CLAD_PACK_PUBKEY" >> "$data/served"
if [ -e "$data/fail" ]; then echo "starting"; echo "clad-local: cannot open the database" >&2; exit $(/bin/cat "$data/fail"); fi
trap 'echo stopped >> "$data/served"; exit 0' TERM
printf '{"version":"x","port":4567,"login_url":"http://127.0.0.1:4567/login/once?t=key%s","pid":%s}' $$ $$ > "$ready.tmp"
/bin/mv "$ready.tmp" "$ready"
while :; do /bin/sleep 0.05; done
"#;

struct Setup {
    user: User,
    server: Server,
    key: Ed25519KeyPair,
}

/// An installed program of `version` whose user has not chosen yet; the release has its local server.
fn setup(name: &str, version: &str) -> Setup {
    let (user, server, key) = (User::new(name), Server::start(), key());
    user.install(version);
    std::fs::remove_file(user.base().join("mode")).unwrap();
    std::fs::remove_file(user.base().join("servers.json")).unwrap();
    let browser = user.root.join("bin/chromium");
    let root = user.root.display();
    std::fs::write(
        &browser,
        format!(
            "#!/bin/sh\n[ \"$1\" = --version ] && {{ echo 'Chromium 161.0'; exit; }}\n\
             printf '%s\\n' \"$*\" >> \"{root}/starts.log\"\n\
             case \"$*\" in */profile\\ *) while [ -e \"{root}/window\" ]; do /bin/sleep 0.05; done;; esac\n"
        ),
    )
    .unwrap();
    for tool in ["tar", "zstd"] {
        std::os::unix::fs::symlink(Path::new("/usr/bin").join(tool), user.root.join("bin").join(tool)).unwrap();
    }
    std::fs::write(user.root.join("window"), "").unwrap();
    let setup = Setup { user, server, key };
    setup.release(version);
    setup
}

impl Setup {
    fn bundle(&self) -> Vec<u8> {
        let dir = self.user.root.join("bundle");
        let bin = dir.join("clad-local/bin");
        std::fs::create_dir_all(&bin).unwrap();
        write_program(&bin.join("clad-local"), SERVER.as_bytes());
        let archive = dir.join("bundle.tar.zst");
        let out = Command::new("tar")
            .arg("--zstd")
            .arg("-C")
            .arg(&dir)
            .arg("-cf")
            .arg(&archive)
            .arg("clad-local")
            .output()
            .unwrap();
        assert!(out.status.success(), "{}", text(&out));
        std::fs::read(archive).unwrap()
    }

    fn path(&self, version: &str, file: &str) -> String {
        format!("/me/clad/releases/download/v{version}/{file}")
    }

    /// The release `version` with its local server, signed.
    fn release(&self, version: &str) {
        let bundle = self.bundle();
        let name = format!("clad-local-{version}-linux-x86_64.tar.zst");
        let hash = ring::digest::digest(&ring::digest::SHA256, &bundle);
        let manifest = format!(
            "clad-desktop manifest 1\nversion {version}\nfile {ASSET} 1 {h}\nfile {name} {} {h}\n",
            bundle.len(),
            h = hex(hash.as_ref())
        );
        let mut s = self.server.served.lock().unwrap();
        let signature = self.key.sign(manifest.as_bytes()).as_ref().to_vec();
        s.files
            .insert(self.path(version, "clad-desktop.manifest.sig"), signature);
        s.files
            .insert(self.path(version, "clad-desktop.manifest"), manifest.into_bytes());
        s.files.insert(self.path(version, &name), bundle);
    }

    fn start(&self, args: &[&str]) -> App {
        let before = self.user.starts().lines().count();
        let mut c = self.server.command(&self.user, &self.key);
        c.env("CLAD_DESKTOP_TEST_GONE_MS", "2000")
            .env("CLAD_DESKTOP_TEST_STOP_MS", "5000")
            .args(args)
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        App {
            child: c.spawn().unwrap(),
            seen: before,
        }
    }

    fn data(&self) -> PathBuf {
        self.user.home().join(".local/share/clad")
    }

    fn served(&self) -> String {
        std::fs::read_to_string(self.data().join("served")).unwrap_or_default()
    }

    fn runtimes(&self) -> Vec<String> {
        let mut names: Vec<_> = std::fs::read_dir(self.user.base().join("runtime"))
            .into_iter()
            .flatten()
            .flatten()
            .map(|e| e.file_name().to_string_lossy().into_owned())
            .collect();
        names.sort();
        names
    }

    fn close_window(&self) {
        std::fs::remove_file(self.user.root.join("window")).unwrap();
    }

    /// The process id of the running fake server.
    fn pid(&self) -> String {
        let ready = std::fs::read_to_string(self.user.base().join("local-ready.json")).unwrap();
        ready.rsplit(':').next().unwrap().trim_end_matches('}').to_string()
    }
}

struct App {
    child: Child,
    /// browser starts looked at so far
    seen: usize,
}

impl Drop for App {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

impl App {
    /// The next start of the browser.
    fn browser(&mut self, user: &User) -> String {
        assert!(
            wait_for(|| user.starts().lines().count() > self.seen),
            "the browser was not started: {}",
            user.starts()
        );
        let line = user.starts().lines().nth(self.seen).unwrap().to_string();
        self.seen += 1;
        line
    }

    /// The page the next window shows.
    fn page(&mut self, user: &User) -> Page {
        let line = self.browser(user);
        assert!(line.contains("/profile "), "{line}");
        self.page_of(&line, user)
    }

    fn page_of(&mut self, line: &str, user: &User) -> Page {
        assert!(line.contains(&format!("--class={}", user.window_id())), "{line}");
        let url = line.split(' ').next().unwrap();
        assert!(
            url.starts_with("--app=file://") && url.contains("connect.html#go=http://127.0.0.1:"),
            "{line}"
        );
        let url = url.split("#go=http://").nth(1).unwrap();
        let url = url.strip_suffix("?migrate").unwrap_or(url);
        let (host, path) = url.split_at(url.find('/').unwrap());
        Page {
            host: host.to_string(),
            path: path.to_string(),
        }
    }

    fn ends(&mut self) -> String {
        let start = Instant::now();
        while self.child.try_wait().unwrap().is_none() {
            assert!(start.elapsed() < Duration::from_secs(15), "the launcher kept running");
            std::thread::sleep(Duration::from_millis(20));
        }
        let mut said = String::new();
        self.child.stdout.take().unwrap().read_to_string(&mut said).unwrap();
        self.child.stderr.take().unwrap().read_to_string(&mut said).unwrap();
        said
    }

    fn running(&mut self) -> bool {
        self.child.try_wait().unwrap().is_none()
    }
}

struct Page {
    host: String,
    path: String,
}

impl Page {
    fn request(&self, method: &str, path: &str, headers: &[(&str, &str)]) -> (u16, String) {
        let mut stream = std::net::TcpStream::connect(&self.host).unwrap();
        let mut head = format!("{method} {path} HTTP/1.1\r\n");
        for (name, value) in headers {
            head += &format!("{name}: {value}\r\n");
        }
        stream.write_all(format!("{head}\r\n").as_bytes()).unwrap();
        let mut reply = Vec::new();
        stream.read_to_end(&mut reply).unwrap();
        let reply = String::from_utf8_lossy(&reply);
        let status = reply.split(' ').nth(1).and_then(|s| s.parse().ok()).unwrap_or(0);
        let body = reply.split_once("\r\n\r\n").map_or("", |r| r.1);
        (status, body.to_string())
    }

    fn get(&self, what: &str) -> (u16, String) {
        self.request("GET", &format!("{}{what}", self.path), &[("Host", &self.host)])
    }

    fn post(&self, what: &str) -> u16 {
        let origin = format!("http://{}", self.host);
        let headers = [("Host", self.host.as_str()), ("Origin", &origin)];
        self.request("POST", &format!("{}{what}", self.path), &headers).0
    }

    /// Polls like the page until the state is `name`.
    fn until(&self, name: &str) -> String {
        let mut last = String::new();
        for _ in 0..100 {
            last = self.get("state?seen=0").1;
            if last.contains(&format!("\"state\":\"{name}\"")) {
                return last;
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        panic!("the state never became {name}: {last}");
    }
}

fn alive(pid: &str) -> bool {
    std::fs::read_to_string(format!("/proc/{pid}/stat")).is_ok_and(|s| !s.contains(") Z "))
}

fn read(path: PathBuf) -> serde_json::Value {
    serde_json::from_slice(&std::fs::read(path).unwrap()).unwrap()
}

#[test]
fn local_is_chosen_downloaded_started_and_stopped_with_the_window() {
    let s = setup("local", "1.2.0");
    let mut app = s.start(&[]);
    let page = app.page(&s.user);
    let (status, html) = page.get("");
    assert!(
        status == 200 && html.contains("'This PC'") && html.contains(">Add server<"),
        "{status}"
    );
    assert_eq!(page.get("icon.png").0, 200);
    let choose = page.until("choose");
    assert!(
        choose.contains("\"local\":true") && choose.contains("\"servers\":[]"),
        "{choose}"
    );
    assert_eq!(s.server.requests(), 0, "nothing is fetched before the choice");
    assert_eq!(page.post("local"), 204);
    let go = page.until("go");
    assert!(go.contains("http://127.0.0.1:4567/login/once?t=key"), "{go}");
    assert!(go.contains("#appv=1.2.0&servers=%7B"), "{go}");
    assert!(
        page.get("state?seen=0").1.contains("\"state\":\"gone\""),
        "the login link is told once"
    );
    assert_eq!(std::fs::read_to_string(s.user.base().join("mode")).unwrap(), "local");
    assert_eq!(s.runtimes(), ["1.2.0"]);
    let served = s.served();
    let key = hex(s.key.public_key().as_ref());
    let want = format!(
        "serve --data {} --port 0 --ready-file {} url={}/me/clad/releases/download/v1.2.0 key={key}",
        s.data().display(),
        s.user.base().join("local-ready.json").display(),
        s.server.url
    );
    assert_eq!(served.trim(), want);
    assert_eq!(s.data().metadata().unwrap().permissions().mode() & 0o777, 0o700);
    // the window's profile: Bambu Studio and the app's own link open from this computer's server without a question
    let preferences = read(s.user.base().join("profile/Default/Preferences"));
    assert_eq!(
        preferences["protocol_handler"],
        serde_json::json!({"allowed_origin_protocol_pairs": {}, "policy": {"auto_launch_protocols_from_origins":
            [{"protocol": "bambustudio", "allowed_origins": ["http://127.0.0.1"]},
             {"protocol": "clad-desktop", "allowed_origins": ["http://127.0.0.1"]}]}})
    );
    let state = read(s.user.base().join("profile/Local State"));
    assert_eq!(state["background_mode"]["enabled"], false);
    // open for longer than the page was silent: the window is what counts now
    std::thread::sleep(Duration::from_millis(2500));
    let pid = s.pid();
    assert!(app.running() && alive(&pid));
    s.close_window();
    assert_eq!(app.ends(), "");
    assert!(!alive(&pid) && s.served().ends_with("stopped\n"), "{}", s.served());
    assert!(!s.user.base().join("local-ready.json").exists());

    // the next start does not ask, and does not download again
    std::fs::write(s.user.root.join("window"), "").unwrap();
    let before = s.server.requests();
    let mut app = s.start(&[]);
    let page = app.page(&s.user);
    page.until("go");
    let downloads = s.server.served.lock().unwrap().requests[before..]
        .iter()
        .filter(|p| p.contains("/download/v"))
        .count();
    assert_eq!(downloads, 0);
    s.close_window();
    app.ends();
}

/// The fake release server is also a Clad that is there.
fn healthy(s: &Setup) {
    let mut served = s.server.served.lock().unwrap();
    served.files.insert("/healthz".into(), br#"{"ok":true}"#.to_vec());
}

/// encodeURIComponent, as far as the addresses here need it.
fn enc(text: &str) -> String {
    text.replace(':', "%3A").replace('/', "%2F").replace(' ', "%20")
}

/// Where the page is told to go.
fn goes(page: &Page) -> String {
    let state: serde_json::Value = serde_json::from_str(&page.until("go")).unwrap();
    state["url"].as_str().unwrap().to_string()
}

/// The window went on to `server` in place.
fn went(s: &Setup, url: &str, server: &str) {
    let want = format!("{server}/?app=1&appv=1.2.0&appname=");
    assert!(url.starts_with(&want), "{url}");
    let list = handed_over(url);
    assert_eq!(list["on"], server);
    assert!(
        list["door"].as_str().unwrap().starts_with("http://127.0.0.1:"),
        "{list}"
    );
    assert_eq!(saved(s)["last"], server);
    assert_eq!(std::fs::read_to_string(s.user.base().join("mode")).unwrap(), "web");
}

/// The launcher's page, as Clad's Settings page gets it with the list.
fn door(line: &str) -> Page {
    let url = handed_over(line)["door"].as_str().unwrap().to_string();
    let (host, path) = url.strip_prefix("http://").unwrap().split_once('/').unwrap();
    Page {
        host: host.to_string(),
        path: format!("/{path}"),
    }
}

/// The window arrives there for `server`.
fn arrive(page: &Page, server: &str) {
    assert_eq!(page.post(&format!("to?url={}", enc(server))), 204);
}

fn starts(s: &Setup) -> usize {
    s.user.starts().lines().count()
}

/// Adds the fake Clad in the chooser and clicks it.
fn open_web(s: &Setup, page: &Page) {
    healthy(s);
    assert_eq!(page.post(&format!("add?address={}", enc(&s.server.url))), 204);
    assert_eq!(page.post(&format!("open?url={}", enc(&s.server.url))), 204);
}

fn opened(s: &Setup, line: &str) {
    let url = line.split(' ').next().unwrap();
    let want = format!("connect.html#open={}&name=127.0.0.1&servers=", enc(&s.server.url));
    assert!(line.contains("/profile ") && url.contains(&want), "{line}");
}

fn saved(s: &Setup) -> serde_json::Value {
    read(s.user.base().join("servers.json"))
}

#[test]
fn a_server_of_the_list_is_opened_and_opens_directly_the_next_time() {
    let s = setup("web", "1.2.0");
    let mut app = s.start(&[]);
    let page = app.page(&s.user);
    page.until("choose");
    open_web(&s, &page);
    went(&s, &goes(&page), &s.server.url);
    assert_eq!(starts(&s), 1, "the chooser's window goes on: {}", s.user.starts());
    assert!(app.running(), "the launcher stays with the window");
    s.close_window();
    app.ends();
    assert!(!s.user.base().join("local-control").exists());
    std::fs::write(s.user.root.join("window"), "").unwrap();
    let mut app = s.start(&[]);
    opened(&s, &app.browser(&s.user));
    s.close_window();
    app.ends();
    // "Switch server" asks again; closing the window changes nothing
    std::fs::write(s.user.root.join("window"), "").unwrap();
    let mut app = s.start(&["--switch-server"]);
    app.page(&s.user).until("choose");
    s.close_window();
    app.ends();
    assert_eq!(std::fs::read_to_string(s.user.base().join("mode")).unwrap(), "web");
    assert_eq!(saved(&s)["last"], s.server.url.as_str());
    let entry = std::fs::read_to_string(s.user.home().join(".local/share/applications/clad-desktop.desktop")).unwrap();
    let exe = s.user.installed().display().to_string().replace('%', "%%");
    assert!(
        entry.contains("Actions=switch-server;\n")
            && entry.contains(&format!("Name=Switch server\nExec=\"{}\" --switch-server\n", exe)),
        "{entry}"
    );
}

#[test]
fn servers_are_added_renamed_and_removed_in_the_chooser() {
    let s = setup("list", "1.2.0");
    let mut app = s.start(&[]);
    let page = app.page(&s.user);
    page.until("choose");
    let url = s.server.url.clone();
    let add = |address: &str, name: &str| {
        let origin = format!("http://{}", page.host);
        let headers = [("Host", page.host.as_str()), ("Origin", &origin)];
        let what = format!("{}add?address={}&name={}", page.path, enc(address), enc(name));
        page.request("POST", &what, &headers)
    };
    // a server that does not answer is not saved
    let (status, body) = add(&url, "");
    assert!(status == 200 && body.contains("Can't reach Clad there."), "{body}");
    assert!(add("not an address", "").1.contains("That is not an address."));
    assert!(!s.user.base().join("servers.json").exists());
    healthy(&s);
    let port = url.rsplit(':').next().unwrap();
    assert_eq!(add(&url, "Work shop").0, 204);
    assert_eq!(add(&format!("HTTP://127.0.0.1:{port}/"), "").0, 204);
    assert_eq!(add(&format!("127.0.0.1:{port}"), "").0, 204);
    assert_eq!(add(&format!("localhost:{port}"), "").0, 204);
    let other = format!("http://localhost:{port}");
    assert_eq!(
        saved(&s)["servers"],
        serde_json::json!([{"name": "Work shop", "url": url}, {"name": "", "url": other}])
    );
    let state = page.until("choose");
    assert!(
        state.contains("\"name\":\"Work shop\"") && state.contains("\"name\":\"localhost\""),
        "{state}"
    );
    assert_eq!(page.post(&format!("rename?url={}&name=Attic", enc(&url))), 204);
    assert!(page.until("choose").contains("\"name\":\"Attic\""));
    // an address that is not in the list opens nothing
    assert_eq!(page.post("open?url=http%3A%2F%2Fevil.example"), 204);
    page.until("choose");
    // every saved server may open the app's links without a question, also one that was never visited
    assert_eq!(page.post(&format!("open?url={}", enc(&other))), 204);
    assert!(goes(&page).starts_with(&format!("{other}/?app=1&")));
    s.close_window();
    app.ends();
    // (the running browser's settings are not rewritten: a server added in the window gets them at the next start)
    std::fs::write(s.user.root.join("window"), "").unwrap();
    let mut app = s.start(&[]);
    app.browser(&s.user);
    s.close_window();
    app.ends();
    let preferences = read(s.user.base().join("profile/Default/Preferences"));
    let handler = &preferences["protocol_handler"];
    for entry in handler["policy"]["auto_launch_protocols_from_origins"]
        .as_array()
        .unwrap()
    {
        assert_eq!(
            entry["allowed_origins"],
            serde_json::json!([url, other, "http://127.0.0.1"]),
            "{entry}"
        );
    }
    for origin in [&url, &other] {
        assert_eq!(handler["allowed_origin_protocol_pairs"][origin]["clad-desktop"], true);
        assert_eq!(handler["allowed_origin_protocol_pairs"][origin]["bambustudio"], true);
    }
    std::fs::write(s.user.root.join("window"), "").unwrap();
    let mut app = s.start(&["--switch-server"]);
    let page = app.page(&s.user);
    page.until("choose");
    assert_eq!(page.post(&format!("remove?url={}", enc(&other))), 204);
    assert_eq!(saved(&s)["servers"], serde_json::json!([{"name": "Attic", "url": url}]));
    s.close_window();
    app.ends();
    // the one used last is gone: the next start asks
    assert_eq!(saved(&s)["last"], "");
    std::fs::write(s.user.root.join("window"), "").unwrap();
    let mut app = s.start(&[]);
    app.page(&s.user).until("choose");
    s.close_window();
    app.ends();
}

#[test]
fn the_address_of_an_earlier_app_becomes_the_first_server() {
    for (name, up) in [("migrate", true), ("migrate-down", false)] {
        let s = setup(name, "1.2.0");
        std::fs::write(s.user.base().join("mode"), "web").unwrap();
        std::fs::create_dir_all(s.user.base().join("profile/Default")).unwrap();
        if up {
            healthy(&s);
        }
        let mut app = s.start(&[]);
        // only a window of the web profile can read what the earlier app saved
        let line = app.browser(&s.user);
        let go = line.split(' ').next().unwrap();
        assert!(line.contains("/profile ") && go.ends_with("?migrate"), "{line}");
        let page = app.page_of(&line, &s.user);
        page.until("wait");
        assert_eq!(page.post(&format!("migrate?url={}", enc(&s.server.url))), 204);
        if up {
            went(&s, &goes(&page), &s.server.url);
            assert_eq!(starts(&s), 1);
        } else {
            let state = page.until("choose");
            assert!(state.contains("\"note\":\"Can't reach 127.0.0.1.\""), "{state}");
        }
        s.close_window();
        app.ends();
        assert_eq!(
            saved(&s),
            serde_json::json!({"servers": [{"name": "", "url": s.server.url}], "last": s.server.url})
        );
        // it is taken over once
        std::fs::write(s.user.root.join("window"), "").unwrap();
        let mut app = s.start(&["--switch-server"]);
        let page = app.page(&s.user);
        assert_eq!(page.post("migrate?url=http%3A%2F%2Fevil.example"), 204);
        assert!(!page.until("choose").contains("evil"));
        s.close_window();
        app.ends();
    }
}

#[test]
fn this_pc_picked_while_taking_over_the_old_address_stays_in_the_window() {
    let s = setup("migrate-local", "1.2.0");
    std::fs::write(s.user.base().join("mode"), "web").unwrap();
    std::fs::create_dir_all(s.user.base().join("profile/Default")).unwrap();
    let mut app = s.start(&["--switch-server"]);
    let line = app.browser(&s.user);
    assert!(line.contains("/profile "), "{line}");
    let page = app.page_of(&line, &s.user);
    assert_eq!(page.post(&format!("migrate?url={}", enc(&s.server.url))), 204);
    page.until("choose");
    assert_eq!(page.post("local"), 204);
    page.until("go");
    std::thread::sleep(Duration::from_millis(2500));
    assert!(app.running() && alive(&s.pid()) && starts(&s) == 1);
    assert_eq!(saved(&s)["servers"][0]["url"], s.server.url.as_str());
    s.close_window();
    app.ends();
}

#[test]
fn the_local_page_refuses_everything_but_itself() {
    let s = setup("local-guard", "1.2.0");
    let mut app = s.start(&[]);
    let page = app.page(&s.user);
    page.until("choose");
    assert_eq!(page.path.len(), 34, "a 128 bit token");
    let state = format!("{}state", page.path);
    let local = format!("{}local", page.path);
    let host = page.host.as_str();
    assert_eq!(page.request("GET", "/state", &[("Host", host)]).0, 404);
    assert_eq!(page.request("GET", &state, &[("Host", "evil.example")]).0, 403);
    assert_eq!(page.request("POST", &local, &[("Host", host)]).0, 403);
    let evil = [("Host", host), ("Origin", "http://evil.example")];
    assert_eq!(page.request("POST", &local, &evil).0, 403);
    page.until("choose");
    s.close_window();
    app.ends();
}

#[test]
fn a_bad_or_interrupted_download_is_not_used_and_can_be_retried() {
    let s = setup("bad-download", "1.2.0");
    std::fs::write(s.user.base().join("mode"), "local").unwrap();
    let bundle = "clad-local-1.2.0-linux-x86_64.tar.zst";
    let sig = s.path("1.2.0", "clad-desktop.manifest.sig");
    s.server.served.lock().unwrap().files.insert(sig, vec![0; 64]);
    let mut app = s.start(&[]);
    let page = app.page(&s.user);
    let error = page.until("error");
    assert!(
        error.contains("not signed with the right key") && error.contains("\"button\":\"Retry\""),
        "{error}"
    );
    assert!(s.runtimes().is_empty());
    let retry = |want: &str| {
        assert_eq!(page.post("retry"), 204);
        let mut error = String::new();
        assert!(
            wait_for(|| {
                let body = page.get("state?seen=0").1;
                body.contains("\"state\":\"error\"") && body.contains(want)
            }),
            "{want}: {error}"
        );
        error.clear();
        assert!(s.runtimes().is_empty(), "something was left behind: {:?}", s.runtimes());
        assert!(s.served().is_empty());
    };
    s.release("1.2.0");
    s.server.served.lock().unwrap().cut = Some((bundle.to_string(), 100));
    retry("broke off");
    s.server.served.lock().unwrap().cut = None;
    let path = s.path("1.2.0", bundle);
    let mut broken = s.server.served.lock().unwrap().files[&path].clone();
    *broken.last_mut().unwrap() ^= 1;
    s.server.served.lock().unwrap().files.insert(path, broken);
    retry("hash");
    s.release("1.2.0");
    assert_eq!(page.post("retry"), 204);
    page.until("go");
    assert_eq!(s.runtimes(), ["1.2.0"]);
    s.close_window();
    app.ends();
}

#[test]
fn a_new_version_gets_its_server_and_the_old_one_goes_once_it_has_started() {
    let s = setup("upgrade", "1.2.0");
    std::fs::write(s.user.base().join("mode"), "local").unwrap();
    let run = |s: &Setup, state: &str| {
        std::fs::write(s.user.root.join("window"), "").unwrap();
        let mut app = s.start(&[]);
        let said = app.page(&s.user).until(state);
        s.close_window();
        app.ends();
        said
    };
    run(&s, "go");
    // the app is updated while the release is out of reach: the server it has is used
    write_program(&s.user.installed(), &program("1.3.0"));
    run(&s, "go");
    assert_eq!(s.runtimes(), ["1.2.0"]);
    // the new one does not start: the old one is kept
    s.release("1.3.0");
    for (code, message) in [
        ("6", "Clad could not start: cannot open the database"),
        ("3", "Clad is already running on this computer."),
        ("4", "Clad cannot use its data folder."),
        ("5", "Clad cannot use a network port."),
    ] {
        std::fs::write(s.data().join("fail"), code).unwrap();
        let error = run(&s, "error");
        assert!(error.contains(message), "{error}");
    }
    assert_eq!(s.runtimes(), ["1.2.0", "1.3.0"]);
    std::fs::remove_file(s.data().join("fail")).unwrap();
    run(&s, "go");
    assert_eq!(s.runtimes(), ["1.3.0"]);
}

#[test]
fn a_second_start_opens_a_window_on_the_running_server() {
    let s = setup("lock", "1.2.0");
    std::fs::write(s.user.base().join("mode"), "local").unwrap();
    let mut first = s.start(&[]);
    first.page(&s.user).until("go");
    let mut second = s.start(&[]);
    let line = second.browser(&s.user);
    assert!(
        line.contains("connect.html#go=http://127.0.0.1:4567/#appv=1.2.0&servers=%7B") && line.contains("/profile "),
        "{line}"
    );
    assert!(handed_over(&line)["door"].is_string(), "{line}");
    assert_eq!(s.served().lines().count(), 1, "one server only");
    let out = run(s.user.command(&s.user.installed()).arg("--uninstall"));
    assert!(
        !out.status.success() && text(&out).contains("Close Clad first"),
        "{}",
        text(&out)
    );
    assert!(first.running());
    s.close_window();
    first.ends();
    second.ends();
}

#[test]
fn a_crashed_server_is_shown_and_restarted() {
    let s = setup("crash", "1.2.0");
    std::fs::write(s.user.base().join("mode"), "local").unwrap();
    let mut app = s.start(&[]);
    app.page(&s.user).until("go");
    let pid = s.pid();
    assert!(Command::new("/bin/kill").args(["-9", &pid]).status().unwrap().success());
    // the window of the dead server is ended, and a new one says what happened
    let page = app.page(&s.user);
    let error = page.until("error");
    assert!(
        error.contains("Clad stopped.") && error.contains("\"button\":\"Restart\""),
        "{error}"
    );
    assert_eq!(page.post("retry"), 204);
    page.until("go");
    assert_ne!(s.pid(), pid);
    s.close_window();
    app.ends();
}

#[test]
fn ending_the_launcher_stops_the_server() {
    let s = setup("signal", "1.2.0");
    std::fs::write(s.user.base().join("mode"), "local").unwrap();
    for signal in ["-TERM", "-KILL"] {
        let mut app = s.start(&[]);
        app.page(&s.user).until("go");
        let pid = s.pid();
        let launcher = app.child.id().to_string();
        assert!(
            Command::new("/bin/kill")
                .args([signal, &launcher])
                .status()
                .unwrap()
                .success()
        );
        assert!(wait_for(|| !alive(&pid)), "{signal}: the server is still running");
        app.ends();
        // (the fake browser of this round)
        s.close_window();
        std::thread::sleep(Duration::from_millis(200));
        std::fs::write(s.user.root.join("window"), "").unwrap();
    }
}

/// The list handed to the Settings page, out of a browser start's address.
fn handed_over(line: &str) -> serde_json::Value {
    let url = line.split(' ').find(|a| a.contains("servers=")).expect(line);
    let mut rest = url.split("servers=").nth(1).expect(line).bytes();
    let mut bytes = Vec::new();
    while let Some(b) = rest.next() {
        bytes.push(match b {
            b'%' => u8::from_str_radix(
                &format!("{}{}", rest.next().unwrap() as char, rest.next().unwrap() as char),
                16,
            )
            .unwrap(),
            b => b,
        });
    }
    serde_json::from_slice(&bytes).unwrap()
}

/// What an entry of the Settings page's list asks for.
fn entry(server: &str) -> String {
    format!("clad-desktop://open?server={}", enc(server))
}

/// Saved servers: the fake Clad by name, and a second one.
fn two_saved(s: &Setup) {
    let text =
        serde_json::json!({"servers": [{"name": "Work shop", "url": s.server.url}, {"url": "http://attic:8801"}]});
    std::fs::write(s.user.base().join("servers.json"), text.to_string()).unwrap();
}

#[test]
fn an_entry_of_the_list_opens_only_a_saved_server() {
    let s = setup("open-entry", "1.2.0");
    std::fs::write(s.user.base().join("mode"), "web").unwrap();
    two_saved(&s);
    let port = s.server.url.rsplit(':').next().unwrap();
    for url in [
        entry("http://evil.example"),
        entry(&format!("{}/", s.server.url)),
        entry(&format!("http://localhost:{port}")),
        entry(""),
        entry("0"),
        format!("{}&x=1", entry(&s.server.url)),
        format!("{}#x", entry(&s.server.url)),
        format!("clad-desktop://open/?server={}", enc(&s.server.url)),
    ] {
        open_url(&s, &url);
    }
    std::thread::sleep(Duration::from_millis(200));
    assert_eq!(s.user.starts(), "");
    // no launcher runs: this start becomes it
    let mut app = s.start(&["--open-url", &entry("http://attic:8801")]);
    let line = app.browser(&s.user);
    assert!(
        line.contains("/profile ") && line.contains("#open=http%3A%2F%2Fattic%3A8801&name=attic&servers="),
        "{line}"
    );
    let mut list = handed_over(&line);
    let link = list.as_object_mut().unwrap().remove("door").unwrap();
    assert!(link.as_str().unwrap().starts_with("http://127.0.0.1:"), "{link}");
    assert_eq!(
        list,
        serde_json::json!({"local": true, "on": "http://attic:8801", "source": true, "servers":
            [{"name": "Work shop", "url": s.server.url}, {"name": "attic", "url": "http://attic:8801"}]})
    );
    assert_eq!(saved(&s)["last"], "http://attic:8801");
    s.close_window();
    app.ends();
}

/// A link of an earlier server's page, which cannot send its window to the launcher's page: the launcher replaces it.
#[test]
fn a_link_to_a_running_launcher_replaces_the_window() {
    let s = setup("entry-local", "1.2.0");
    std::fs::write(s.user.base().join("mode"), "local").unwrap();
    two_saved(&s);
    let mut app = s.start(&[]);
    let line = app.browser(&s.user);
    app.page_of(&line, &s.user).until("go");
    let pid = s.pid();
    open_url(&s, &entry(&s.server.url));
    let web = app.browser(&s.user);
    assert_eq!(handed_over(&web)["on"], s.server.url.as_str());
    assert!(wait_for(|| !alive(&pid)));
    assert_eq!(s.served().matches("stopped").count(), 1, "{}", s.served());
    assert_eq!(std::fs::read_to_string(s.user.base().join("mode")).unwrap(), "web");
    assert_eq!(saved(&s)["last"], s.server.url.as_str());
    open_url(&s, &entry("local"));
    app.page(&s.user).until("go");
    assert_eq!(std::fs::read_to_string(s.user.base().join("mode")).unwrap(), "local");
    s.close_window();
    app.ends();
    assert_eq!(s.served().matches("serve --data").count(), 2, "{}", s.served());
}

#[test]
fn the_window_goes_from_web_to_web_in_place() {
    let s = setup("inplace-web", "1.2.0");
    std::fs::write(s.user.base().join("mode"), "web").unwrap();
    healthy(&s);
    let port = s.server.url.rsplit(':').next().unwrap();
    let other = format!("http://localhost:{port}");
    let text = serde_json::json!({"servers": [{"url": s.server.url}, {"url": other}], "last": s.server.url});
    std::fs::write(s.user.base().join("servers.json"), text.to_string()).unwrap();
    let mut app = s.start(&[]);
    let line = app.browser(&s.user);
    opened(&s, &line);
    let page = door(&line);
    for server in [&other, &s.server.url] {
        arrive(&page, server);
        let url = goes(&page);
        went(&s, &url, server);
        let list = handed_over(&url);
        assert_eq!(list["servers"].as_array().unwrap().len(), 2, "{list}");
        assert!(page.get("state?seen=0").1.contains("\"state\":\"gone\""));
    }
    // a server that is not in the list: the list. One that does not answer: the list, saying so
    arrive(&page, "http://evil.example");
    assert!(page.until("choose").contains("\"note\":\"\""));
    s.server.served.lock().unwrap().files.remove("/healthz");
    arrive(&page, &other);
    assert!(wait_for(|| page
        .get("state?seen=0")
        .1
        .contains("Can't reach localhost.")));
    assert_eq!(saved(&s)["last"], s.server.url.as_str());
    // one window all along, and the launcher stays with it
    assert_eq!(starts(&s), 1, "{}", s.user.starts());
    assert!(app.running());
    s.close_window();
    app.ends();
}

#[test]
fn the_window_goes_to_this_pc_and_away_again_in_place() {
    let s = setup("inplace-local", "1.2.0");
    std::fs::write(s.user.base().join("mode"), "web").unwrap();
    two_saved(&s);
    healthy(&s);
    let mut saved_list = saved(&s);
    saved_list["last"] = s.server.url.clone().into();
    std::fs::write(s.user.base().join("servers.json"), saved_list.to_string()).unwrap();
    let mut app = s.start(&[]);
    let line = app.browser(&s.user);
    let page = door(&line);
    assert!(s.served().is_empty());
    arrive(&page, "local");
    let url = goes(&page);
    assert!(
        url.starts_with("http://127.0.0.1:4567/login/once?t=key") && url.contains("#appv=1.2.0&servers="),
        "{url}"
    );
    assert_eq!(handed_over(&url)["on"], "local");
    assert_eq!(std::fs::read_to_string(s.user.base().join("mode")).unwrap(), "local");
    let pid = s.pid();
    // the list from This PC's page, and This PC again: the same server, and no login link that was used already
    arrive(&page, "");
    page.until("choose");
    assert!(alive(&pid));
    assert_eq!(page.post("local"), 204);
    let again = goes(&page);
    assert!(
        again.starts_with("http://127.0.0.1:4567/#appv=1.2.0&servers="),
        "{again}"
    );
    assert_eq!(s.served().matches("serve --data").count(), 1, "{}", s.served());
    // away: it is stopped, once
    arrive(&page, &s.server.url);
    went(&s, &goes(&page), &s.server.url);
    assert!(!alive(&pid));
    assert!(!s.user.base().join("local-ready.json").exists());
    s.close_window();
    app.ends();
    let served = s.served();
    assert_eq!(served.matches("serve --data").count(), 1, "{served}");
    assert_eq!(served.matches("stopped").count(), 1, "{served}");
    assert_eq!(starts(&s), 1, "{}", s.user.starts());
}

#[test]
fn another_origin_cannot_get_the_login_link_of_this_pc() {
    let s = setup("inplace-guard", "1.2.0");
    std::fs::write(s.user.base().join("mode"), "web").unwrap();
    two_saved(&s);
    let mut app = s.start(&["--open-url", &entry("http://attic:8801")]);
    let line = app.browser(&s.user);
    let page = door(&line);
    let host = page.host.as_str();
    // what a server's page can send: a POST with its own origin, refused; a GET with a query, which does nothing
    for what in ["to?url=local", "local", "switch?url=local", "retry"] {
        let headers = [("Host", host), ("Origin", "http://attic:8801")];
        assert_eq!(
            page.request("POST", &format!("{}{what}", page.path), &headers).0,
            403,
            "{what}"
        );
        assert_eq!(
            page.request("POST", &format!("{}{what}", page.path), &[("Host", host)])
                .0,
            403,
            "{what}"
        );
    }
    let (status, body) = page.get("?to=local");
    assert!(status == 200 && !body.contains("login/once"), "{body}");
    assert_eq!(
        page.request("GET", &format!("{}state", page.path), &[("Host", "attic:8801")])
            .0,
        403
    );
    std::thread::sleep(Duration::from_millis(300));
    assert!(s.served().is_empty() && !s.user.base().join("local-ready.json").exists());
    // and nothing it can read is let through to another origin, or into a frame
    let mut stream = std::net::TcpStream::connect(host).unwrap();
    write!(
        stream,
        "GET {}state HTTP/1.1\r\nHost: {host}\r\nOrigin: http://attic:8801\r\n\r\n",
        page.path
    )
    .unwrap();
    let mut reply = String::new();
    stream.read_to_string(&mut reply).unwrap();
    assert!(!reply.to_lowercase().contains("access-control-"), "{reply}");
    assert!(
        reply.contains("frame-ancestors 'none'") && reply.contains("Cross-Origin-Opener-Policy: same-origin"),
        "{reply}"
    );
    s.close_window();
    app.ends();
}

const SWITCH: &str = "clad-desktop://switch-server";

/// What the desktop does with the link of the Settings page.
fn open_url(s: &Setup, url: &str) {
    let out = run(s.user.command(&s.user.installed()).args(["--open-url", url]));
    assert!(out.status.success(), "{}", text(&out));
}

#[test]
fn only_the_exact_link_does_anything() {
    let s = setup("open-url", "1.2.0");
    std::fs::write(s.user.base().join("mode"), "web").unwrap();
    for url in [
        "clad-desktop://switch-server/",
        "clad-desktop://switch-server?x=1",
        "clad-desktop://switch-server#x",
        "CLAD-DESKTOP://switch-server",
        "clad-desktop://uninstall",
        "--uninstall",
        "",
    ] {
        open_url(&s, url);
    }
    for args in [&["--open-url"] as &[&str], &["--open-url", SWITCH, "more"] as &[&str]] {
        assert!(run(s.user.command(&s.user.installed()).args(args)).status.success());
    }
    std::thread::sleep(Duration::from_millis(200));
    assert_eq!(s.user.starts(), "");
    assert!(s.user.installed().exists());
}

#[test]
fn a_switch_stops_the_running_server_once_and_asks() {
    let s = setup("switch", "1.2.0");
    std::fs::write(s.user.base().join("mode"), "local").unwrap();
    let mut app = s.start(&[]);
    app.page(&s.user).until("go");
    let pid = s.pid();
    let control = s.user.base().join("local-control");
    assert_eq!(control.metadata().unwrap().permissions().mode() & 0o777, 0o600);
    // the link: the launcher that runs does it, this start only tells it
    open_url(&s, SWITCH);
    let page = app.page(&s.user);
    page.until("choose");
    assert!(!alive(&pid));
    assert_eq!(s.served().matches("stopped").count(), 1, "{}", s.served());
    // Local again: the server is started anew
    assert_eq!(page.post("local"), 204);
    page.until("go");
    let pid = s.pid();
    assert!(alive(&pid));
    // the menu's "Switch server" goes the same way
    let out = run(s.user.command(&s.user.installed()).arg("--switch-server"));
    assert!(out.status.success(), "{}", text(&out));
    let page = app.page(&s.user);
    page.until("choose");
    open_web(&s, &page);
    went(&s, &goes(&page), &s.server.url);
    assert!(!alive(&pid));
    s.close_window();
    app.ends();
    let served = s.served();
    assert_eq!(served.matches("serve --data").count(), 2, "{served}");
    assert_eq!(served.matches("stopped").count(), 2, "{served}");
    assert!(!control.exists());
}

/// A window without a launcher (an earlier app's) makes way for the chooser: there is never a second one.
#[test]
fn a_window_without_a_launcher_makes_way_for_the_chooser() {
    let s = setup("switch-web", "1.2.0");
    std::fs::write(s.user.base().join("mode"), "web").unwrap();
    // the open window, as its browser appears to the system
    let profile = s.user.base().join("profile");
    let mut window = Command::new("/bin/sh")
        .args(["-c", "read line", "sh"])
        .arg(format!("--user-data-dir={}", profile.display()))
        .stdin(Stdio::piped())
        .spawn()
        .unwrap();
    let mut app = s.start(&["--open-url", SWITCH]);
    let page = app.page(&s.user);
    assert!(
        wait_for_exit(&mut window),
        "the old window stayed open next to the chooser"
    );
    page.until("choose");
    // a second click while it is open does nothing new
    open_url(&s, SWITCH);
    s.close_window();
    app.ends();
    assert!(s.served().is_empty());
}

fn wait_for_exit(child: &mut Child) -> bool {
    let start = Instant::now();
    while child.try_wait().unwrap().is_none() {
        if start.elapsed() > Duration::from_secs(10) {
            let _ = child.kill();
            return false;
        }
        std::thread::sleep(Duration::from_millis(20));
    }
    true
}

#[test]
fn uninstall_removes_the_server_and_keeps_projects_unless_asked() {
    for (answers, runtime_left, data_left) in [
        (None, false, true),
        (Some("\n\n"), false, true),
        (Some("n\nn\n"), true, true),
        (Some("y\ny\n"), false, false),
    ] {
        let s = setup("uninstall", "1.2.0");
        std::fs::write(s.user.base().join("mode"), "local").unwrap();
        let mut app = s.start(&[]);
        app.page(&s.user).until("go");
        s.close_window();
        app.ends();
        // (an earlier app's second profile)
        std::fs::create_dir_all(s.user.base().join("local-profile")).unwrap();
        let mut c = s.user.command(&s.user.installed());
        c.arg("--uninstall").stdout(Stdio::piped()).stderr(Stdio::piped());
        if answers.is_some() {
            c.env("CLAD_DESKTOP_TEST_TTY", "1").stdin(Stdio::piped());
        }
        let mut child = c.spawn().unwrap();
        if let Some(answers) = answers {
            child.stdin.take().unwrap().write_all(answers.as_bytes()).unwrap();
        }
        let out = child.wait_with_output().unwrap();
        let said = text(&out);
        assert!(out.status.success() && said.contains("removed"), "{said}");
        assert_eq!(s.user.base().join("runtime").exists(), runtime_left, "{answers:?}");
        assert_eq!(s.data().exists(), data_left, "{answers:?}");
        assert_eq!(said.contains("projects are kept"), data_left, "{said}");
        assert!(!s.user.installed().exists() && !s.user.base().join("local-profile").exists());
        assert_eq!(s.user.base().exists(), runtime_left, "{answers:?}");
    }
}

#[test]
fn bambu_studio_is_allowed_for_the_servers_visited() {
    let s = setup("bambu", "1.2.0");
    s.user.saved_server();
    std::fs::write(s.user.base().join("mode"), "web").unwrap();
    let profile = s.user.base().join("profile/Default");
    std::fs::create_dir_all(&profile).unwrap();
    // as in the browser's history: the addresses among other bytes, only those with the app's mark count
    let history = b"\x00\x11http://192.168.1.20:8801/?app=1Clad\x00https://clad.example.org/?app=1\x07\
        http://other.example/page\x00file:///x/?app=1\x00";
    std::fs::write(profile.join("History"), history).unwrap();
    std::fs::write(
        profile.join("History-wal"),
        b"\x05http://[fd00::2]:8801/?app=1\x00http://192.168.1.20:8801/?app=1",
    )
    .unwrap();
    let before = r#"{"protocol_handler":{"allowed_origin_protocol_pairs":{"https://other.example":{"mailto":true}},
        "policy":{"auto_launch_protocols_from_origins":[{"protocol":"zoom","allowed_origins":["x"]},
        {"protocol":"bambustudio","allowed_origins":["http://old:1"]}]}}}"#;
    std::fs::write(profile.join("Preferences"), before).unwrap();
    let mut app = s.start(&[]);
    app.browser(&s.user);
    s.close_window();
    app.ends();
    let handler = read(profile.join("Preferences"))["protocol_handler"].clone();
    let origins = [
        "http://192.168.1.20:8801",
        "http://[fd00::2]:8801",
        "https://clad.example.org",
    ];
    // This PC's own Clad is in the same profile
    let with_own: Vec<&str> = origins.iter().copied().chain(["http://127.0.0.1"]).collect();
    let mut pairs = serde_json::json!({"https://other.example": {"mailto": true}});
    for origin in origins {
        pairs[origin] = serde_json::json!({"bambustudio": true, "clad-desktop": true});
    }
    assert_eq!(handler["allowed_origin_protocol_pairs"], pairs);
    assert_eq!(
        handler["policy"]["auto_launch_protocols_from_origins"],
        serde_json::json!([{"protocol": "zoom", "allowed_origins": ["x"]},
            {"protocol": "bambustudio", "allowed_origins": with_own},
            {"protocol": "clad-desktop", "allowed_origins": with_own}])
    );
}

#[test]
fn an_app_without_local_mode_still_updates_from_a_release_with_bundles() {
    let (user, server, key) = (User::new("old-app"), Server::start(), key());
    user.install("1.0.0");
    let new = program("1.2.0");
    server.publish(&key, "1.2.0", &new);
    let manifest = "/me/clad/releases/latest/download/clad-desktop.manifest";
    let mut s = server.served.lock().unwrap();
    let mut extended = s.files[manifest].clone();
    for name in [
        "clad-local-1.2.0-linux-x86_64.tar.zst",
        "clad-pack-sim-1.2.0-linux-x86_64.tar.zst",
    ] {
        extended.extend_from_slice(format!("file {name} 900000000 {}\n", "ab".repeat(32)).as_bytes());
    }
    s.files
        .insert(format!("{manifest}.sig"), key.sign(&extended).as_ref().to_vec());
    s.files.insert(manifest.to_string(), extended);
    drop(s);
    let out = run(server.command(&user, &key).arg("--check-update"));
    assert!(out.status.success() && user.version() == "1.2.0", "{}", text(&out));
}
