mod common;

use std::time::Duration;

use common::*;
#[cfg(unix)]
use ring::signature::{Ed25519KeyPair, KeyPair};

/// Installs 1.0.0, publishes `version`, runs --check-update and returns what it said.
fn check(name: &str, version: &str, change: impl FnOnce(&Server, &mut Vec<u8>)) -> (User, String, bool) {
    let (user, server, key) = (User::new(name), Server::start(), key());
    user.install("1.0.0");
    let mut new = program(version);
    server.publish(&key, version, &new);
    change(&server, &mut new);
    let out = run(server.command(&user, &key).arg("--check-update"));
    (user, text(&out), out.status.success())
}

/// Nothing was changed and nothing is left behind.
fn untouched(user: &User) {
    assert_eq!(user.version(), "1.0.0");
    assert!(
        !user.installed().with_extension("new").exists(),
        "a download was left behind"
    );
    assert!(!user.installed().with_extension("old").exists());
}

#[test]
fn a_newer_release_is_installed_and_the_previous_one_kept() {
    let (user, said, ok) = check("newer", "1.2.0", |_, _| {});
    assert!(ok && said.contains("Updated to Clad desktop 1.2.0"), "{said}");
    assert_eq!(user.version(), "1.2.0");
    assert_eq!(
        std::fs::read(user.installed().with_extension("old")).unwrap(),
        program("1.0.0")
    );
    assert!(!user.installed().with_extension("new").exists());
}

#[test]
fn same_older_and_prerelease_versions_are_not_installed() {
    for version in ["1.0.0", "0.9.0", "2.0.0-rc.1"] {
        let (user, said, ok) = check("not-newer", version, |_, _| {});
        assert!(ok && said.contains("up to date"), "{version}: {said}");
        untouched(&user);
    }
}

#[test]
fn a_wrong_or_missing_signature_is_refused() {
    let (user, said, ok) = check("signature", "1.2.0", |server, new| server.publish(&key(), "1.2.0", new));
    assert!(!ok && said.contains("not signed with the right key"), "{said}");
    untouched(&user);
    // signed properly, but the manifest was changed afterwards
    let (user, said, ok) = check("tampered", "1.2.0", |server, _| {
        let mut s = server.served.lock().unwrap();
        let manifest = s
            .files
            .get_mut("/me/clad/releases/latest/download/clad-desktop.manifest")
            .unwrap();
        *manifest = String::from_utf8(manifest.clone())
            .unwrap()
            .replace("1.2.0", "1.3.0")
            .into_bytes();
    });
    assert!(!ok && said.contains("not signed with the right key"), "{said}");
    untouched(&user);
    let (user, _, ok) = check("unsigned", "1.2.0", |server, _| {
        server
            .served
            .lock()
            .unwrap()
            .files
            .remove("/me/clad/releases/latest/download/clad-desktop.manifest.sig");
    });
    assert!(!ok);
    untouched(&user);
}

#[test]
fn a_wrong_hash_or_size_or_a_truncated_download_is_refused() {
    let replace = |server: &Server, body: Vec<u8>| {
        server
            .served
            .lock()
            .unwrap()
            .files
            .insert(format!("/me/clad/releases/download/v1.2.0/{ASSET}"), body);
    };
    let (user, said, ok) = check("hash", "1.2.0", |server, new| {
        *new.last_mut().unwrap() ^= 1;
        replace(server, new.clone());
    });
    assert!(!ok && said.contains("hash"), "{said}");
    untouched(&user);
    let (user, said, ok) = check("longer", "1.2.0", |server, new| {
        new.push(0);
        replace(server, new.clone());
    });
    assert!(!ok && said.contains("size"), "{said}");
    untouched(&user);
    let (user, said, ok) = check("shorter", "1.2.0", |server, new| {
        new.truncate(1000);
        replace(server, new.clone());
    });
    assert!(!ok && said.contains("size"), "{said}");
    untouched(&user);
    let (user, said, ok) = check("truncated", "1.2.0", |server, _| {
        server.served.lock().unwrap().cut = Some((ASSET.to_string(), 5000));
    });
    assert!(!ok && said.contains("broke off"), "{said}");
    untouched(&user);
}

#[test]
fn a_new_program_that_does_not_run_is_not_installed() {
    let (user, server, key) = (User::new("broken"), Server::start(), key());
    user.install("1.0.0");
    // neither a program at all, nor one that says it is a different version than the manifest
    for broken in [b"this is not a program".to_vec(), program("1.1.0")] {
        server.publish(&key, "1.2.0", &broken);
        let out = run(server.command(&user, &key).arg("--check-update"));
        assert!(
            !out.status.success() && text(&out).contains("does not run"),
            "{}",
            text(&out)
        );
        untouched(&user);
    }
}

#[test]
fn offline_is_an_error_only_when_asked() {
    let (user, server, key) = (User::new("offline"), Server::start(), key());
    user.install("1.0.0");
    let offline = |arg: Option<&str>| {
        let mut c = server.command(&user, &key);
        c.env("CLAD_DESKTOP_TEST_URL", "http://127.0.0.1:1").args(arg);
        run(&mut c)
    };
    let out = offline(Some("--check-update"));
    assert!(
        !out.status.success() && text(&out).contains("could not download"),
        "{}",
        text(&out)
    );
    let out = offline(None);
    assert!(out.status.success() && text(&out).is_empty(), "{}", text(&out));
    untouched(&user);
}

#[test]
fn without_a_repository_updating_is_off() {
    let user = User::new("off");
    user.install("1.0.0");
    let out = run(user.command(&user.installed()).arg("--check-update"));
    assert!(
        out.status.success() && text(&out).contains("Updating is off"),
        "{}",
        text(&out)
    );
}

// ---------------------------------------------------------------- the update window (unix: the fake browser)

/// A started program that is showing (or not) the update window, and the window's address as the browser was given it.
#[cfg(unix)]
struct Started {
    child: std::process::Child,
    host: String,
    path: String,
}

#[cfg(unix)]
impl Drop for Started {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

#[cfg(unix)]
fn popups(user: &User) -> Vec<String> {
    let starts = user.starts();
    let lines = starts.lines().filter(|l| l.starts_with("--app=http://127.0.0.1:"));
    lines.map(String::from).collect()
}

#[cfg(unix)]
fn spawn_command(server: &Server, user: &User, key: &Ed25519KeyPair) -> std::process::Command {
    let mut c = server.command(user, key);
    c.env("CLAD_DESKTOP_TEST_GONE_MS", "1500")
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::piped());
    c
}

#[cfg(unix)]
fn spawn(server: &Server, user: &User, key: &Ed25519KeyPair) -> std::process::Child {
    spawn_command(server, user, key).spawn().unwrap()
}

/// Starts the installed program and waits for the update window.
#[cfg(unix)]
fn start_asking(server: &Server, user: &User, key: &Ed25519KeyPair) -> Started {
    let before = popups(user).len();
    let child = spawn(server, user, key);
    assert!(
        wait_for(|| popups(user).len() > before),
        "no update window: {}",
        user.starts()
    );
    let line = popups(user).pop().unwrap();
    let class = format!("--class={}", user.window_id());
    let data = format!("--user-data-dir={}/popup-profile ", user.base().display());
    for arg in [&data, "--window-size=420,300", &class] {
        assert!(line.contains(arg), "{line}");
    }
    assert!(!line.contains("--start-maximized"), "{line}");
    let url = line.split(' ').next().unwrap().trim_start_matches("--app=http://");
    let (host, path) = url.split_at(url.find('/').unwrap());
    Started {
        child,
        host: host.to_string(),
        path: path.to_string(),
    }
}

/// Starts the installed program where no window is expected: it must end by itself.
#[cfg(unix)]
fn start_quiet(server: &Server, user: &User, key: &Ed25519KeyPair) {
    let before = popups(user).len();
    let out = spawn(server, user, key).wait_with_output().unwrap();
    assert!(out.status.success() && text(&out).is_empty(), "{}", text(&out));
    std::thread::sleep(Duration::from_millis(100));
    assert_eq!(popups(user).len(), before, "an update window was opened");
}

#[cfg(unix)]
fn request(host: &str, method: &str, path: &str, headers: &[(&str, &str)]) -> (u16, String) {
    use std::io::{Read, Write};
    let mut stream = std::net::TcpStream::connect(host).unwrap();
    let mut head = format!("{method} {path} HTTP/1.1\r\n");
    for (name, value) in headers {
        head += &format!("{name}: {value}\r\n");
    }
    stream.write_all(format!("{head}\r\n").as_bytes()).unwrap();
    let mut reply = Vec::new();
    stream.read_to_end(&mut reply).unwrap();
    let reply = String::from_utf8_lossy(&reply).into_owned();
    let status = reply.split(' ').nth(1).unwrap().parse().unwrap();
    (status, reply.split_once("\r\n\r\n").unwrap().1.to_string())
}

#[cfg(unix)]
impl Started {
    fn get(&self, what: &str) -> (u16, String) {
        request(
            &self.host,
            "GET",
            &format!("{}{what}", self.path),
            &[("Host", &self.host)],
        )
    }

    fn post(&self, what: &str) -> u16 {
        let origin = format!("http://{}", self.host);
        let headers = [("Host", self.host.as_str()), ("Origin", &origin)];
        request(&self.host, "POST", &format!("{}{what}", self.path), &headers).0
    }

    /// Polls like the page until the state is `name`.
    fn until(&self, name: &str) -> String {
        for _ in 0..50 {
            let body = self.get("state?seen=0").1;
            if body.contains(&format!("\"state\":\"{name}\"")) {
                return body;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        panic!("the state never became {name}");
    }

    fn ends(mut self) {
        assert!(
            wait_for_child(&mut self.child),
            "the program kept running after the window was done"
        );
    }
}

#[cfg(unix)]
fn wait_for_child(child: &mut std::process::Child) -> bool {
    let start = std::time::Instant::now();
    while start.elapsed() < Duration::from_secs(8) {
        if let Some(status) = child.try_wait().unwrap() {
            return status.success();
        }
        std::thread::sleep(Duration::from_millis(20));
    }
    false
}

/// An installed 1.0.0 and a published newer release.
#[cfg(unix)]
fn newer(name: &str) -> (User, Server, Ed25519KeyPair) {
    let (user, server, key) = (User::new(name), Server::start(), key());
    user.install("1.0.0");
    server.publish(&key, "1.2.0", &program("1.2.0"));
    (user, server, key)
}

#[cfg(unix)]
fn downloads(server: &Server) -> usize {
    let served = server.served.lock().unwrap();
    served.requests.iter().filter(|p| p.ends_with(ASSET)).count()
}

/// The note of an earlier time, so that it is "the next day".
#[cfg(unix)]
fn age(user: &User, file: &str, seconds: u64) {
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap();
    std::fs::write(user.base().join(file), (now.as_secs() - seconds).to_string()).unwrap();
}

#[cfg(unix)]
#[test]
fn a_newer_release_is_asked_about_and_only_installed_on_update() {
    let (user, server, key) = newer("ask");
    let window = start_asking(&server, &user, &key);
    let (status, page) = window.get("");
    assert!(
        status == 200 && page.contains("Update") && page.contains("Later"),
        "{status}"
    );
    assert_eq!(window.get("icon.png").0, 200);
    let state = window.until("ask");
    assert!(
        state.contains("\"new\":\"1.2.0\"") && state.contains("\"old\":\"1.0.0\""),
        "{state}"
    );
    assert_eq!((downloads(&server), user.version().as_str()), (0, "1.0.0"));
    assert_eq!(window.post("update"), 204);
    window.until("done");
    assert_eq!(user.version(), "1.2.0");
    assert!(user.installed().with_extension("old").exists());
    window.ends(); // the final answer was given
    age(&user, "last-check", 2 * 3600);
    age(&user, "later", 2 * 86400);
    start_quiet(&server, &user, &key); // up to date now
}

#[cfg(unix)]
#[test]
fn later_or_closing_asks_again_a_day_later() {
    let (user, server, key) = newer("later");
    let window = start_asking(&server, &user, &key);
    window.until("ask");
    assert_eq!(window.post("later"), 204);
    window.ends();
    let asked = server.requests();
    start_quiet(&server, &user, &key);
    assert_eq!(server.requests(), asked, "checked twice within an hour");
    age(&user, "last-check", 2 * 3600);
    start_quiet(&server, &user, &key);
    let looked = server.requests();
    assert!(looked > asked, "Settings' Update button needs the check");
    start_quiet(&server, &user, &key);
    assert_eq!(server.requests(), looked, "looked twice within an hour");
    age(&user, "later", 86400 + 60);
    let window = start_asking(&server, &user, &key);
    // closed: the page stops asking, and the program ends
    window.until("ask");
    window.ends();
    age(&user, "last-check", 2 * 3600);
    start_quiet(&server, &user, &key);
    assert_eq!((downloads(&server), user.version().as_str()), (0, "1.0.0"));
}

#[cfg(unix)]
#[test]
fn without_an_answer_to_later_a_check_is_made_once_an_hour() {
    let (user, server, key) = (User::new("hourly"), Server::start(), key());
    user.install("1.0.0");
    server.publish(&key, "1.0.0", &program("1.0.0"));
    start_quiet(&server, &user, &key);
    let asked = server.requests();
    assert_eq!(asked, 2, "the manifest and its signature only");
    start_quiet(&server, &user, &key);
    assert_eq!(server.requests(), asked);
    age(&user, "last-check", 3600 + 60);
    start_quiet(&server, &user, &key);
    assert_eq!(server.requests(), 2 * asked);
}

#[cfg(unix)]
#[test]
fn the_update_window_refuses_everything_but_its_own_page() {
    let (user, server, key) = newer("guard");
    let window = start_asking(&server, &user, &key);
    let (host, path) = (window.host.clone(), window.path.clone());
    let origin = format!("http://{host}");
    let state = format!("{path}state");
    let update = format!("{path}update");
    assert!(path.len() == 34, "a 128 bit token: {path}");
    for wrong in ["/", "/state", "/0123456789abcdef0123456789abcdef/state"] {
        assert_eq!(request(&host, "GET", wrong, &[("Host", &host)]).0, 404, "{wrong}");
    }
    assert_eq!(request(&host, "GET", &state, &[]).0, 403);
    for bad in ["evil.example", "localhost:1", "127.0.0.1"] {
        assert_eq!(request(&host, "GET", &state, &[("Host", bad)]).0, 403, "{bad}");
    }
    assert_eq!(
        request(&host, "GET", &state, &[("Host", &host), ("Host", "evil")]).0,
        403
    );
    assert_eq!(request(&host, "POST", &update, &[("Host", &host)]).0, 403);
    for bad in ["http://evil.example", "null", "http://127.0.0.1"] {
        let headers = [("Host", host.as_str()), ("Origin", bad)];
        assert_eq!(request(&host, "POST", &update, &headers).0, 403, "{bad}");
    }
    let headers = [("Host", host.as_str()), ("Origin", origin.as_str())];
    assert_eq!(request(&host, "GET", &update, &headers).0, 404, "a change by GET");
    assert_eq!(request(&host, "GET", &format!("{path}../{ASSET}"), &headers).0, 404);
    window.until("ask");
    assert_eq!((downloads(&server), user.version().as_str()), (0, "1.0.0"));
}

#[cfg(unix)]
#[test]
fn a_failed_update_is_shown_and_can_be_retried() {
    let (user, server, key) = newer("retry");
    server.served.lock().unwrap().cut = Some((ASSET.to_string(), 5000));
    let window = start_asking(&server, &user, &key);
    window.until("ask");
    assert_eq!(window.post("update"), 204);
    let state = window.until("error");
    assert!(
        state.contains("Update failed") && state.contains("broke off"),
        "{state}"
    );
    assert_eq!(user.version(), "1.0.0");
    server.served.lock().unwrap().cut = None;
    assert_eq!(window.post("update"), 204);
    window.until("done");
    assert_eq!(user.version(), "1.2.0");
    window.ends();
}

#[cfg(unix)]
#[test]
fn a_bad_signature_or_no_network_shows_nothing() {
    let (user, server, k) = newer("unsigned");
    server.publish(&key(), "1.2.0", &program("1.2.0"));
    start_quiet(&server, &user, &k);
    assert_eq!(downloads(&server), 0);
    age(&user, "last-check", 2 * 3600);
    let mut c = server.command(&user, &k);
    c.env("CLAD_DESKTOP_TEST_URL", "http://127.0.0.1:1");
    let out = run(&mut c);
    assert!(out.status.success() && text(&out).is_empty(), "{}", text(&out));
    assert!(popups(&user).is_empty());
    untouched(&user);
}

#[cfg(unix)]
#[test]
fn two_starts_show_one_update_window() {
    let (user, server, key) = newer("two-windows");
    server.served.lock().unwrap().delay = Duration::from_millis(500);
    let mut a = spawn(&server, &user, &key);
    let mut b = spawn(&server, &user, &key);
    assert!(wait_for(|| !popups(&user).is_empty()));
    assert!(wait_for_child(&mut a) && wait_for_child(&mut b));
    assert_eq!(popups(&user).len(), 1, "{}", user.starts());
    assert_eq!(user.starts().lines().count(), 3, "both opened Clad itself");
}

#[test]
fn two_starts_at_once_do_not_collide() {
    let (user, server, key) = (User::new("twice"), Server::start(), key());
    user.install("1.0.0");
    server.publish(&key, "1.2.0", &program("1.2.0"));
    server.served.lock().unwrap().delay = Duration::from_millis(700);
    let spawn = || {
        let mut c = server.command(&user, &key);
        c.arg("--check-update")
            .stdout(std::process::Stdio::piped())
            .stderr(std::process::Stdio::piped());
        c.spawn().unwrap()
    };
    let (a, b) = (spawn(), spawn());
    let (a, b) = (a.wait_with_output().unwrap(), b.wait_with_output().unwrap());
    let said = text(&a) + &text(&b);
    assert!(a.status.success() && b.status.success(), "{said}");
    assert_eq!(said.matches("Updated to").count(), 1, "{said}");
    assert!(said.contains("Another update check is running"), "{said}");
    assert_eq!(user.version(), "1.2.0");
}

/// The release workflow's signing script makes what the program accepts.
#[cfg(unix)]
#[test]
fn a_release_signed_by_sign_sh_is_accepted() {
    use std::process::Command;
    let (user, server) = (User::new("signsh"), Server::start());
    user.install("1.0.0");
    let dist = user.root.join("dist dir");
    std::fs::create_dir(&dist).unwrap();
    std::fs::write(dist.join("clad-desktop-linux-x86_64"), program("1.2.0")).unwrap();
    std::fs::write(dist.join("clad-desktop-windows-x86_64.exe"), "windows").unwrap();
    for name in [
        "clad-local-1.2.0-linux-x86_64.tar.zst",
        "clad-pack-sim-1.2.0-linux-x86_64.tar.zst",
    ] {
        std::fs::write(dist.join(name), "archive").unwrap();
    }
    let pem = user.root.join("throwaway.pem");
    let openssl = |args: &[&str]| {
        let out = Command::new("openssl").args(args).output().unwrap();
        assert!(out.status.success(), "{}", text(&out));
        out.stdout
    };
    openssl(&["genpkey", "-algorithm", "ed25519", "-out", pem.to_str().unwrap()]);
    let public = openssl(&["pkey", "-in", pem.to_str().unwrap(), "-pubout", "-outform", "DER"]);
    let script = concat!(env!("CARGO_MANIFEST_DIR"), "/sign.sh");
    let out = Command::new("sh")
        .arg(script)
        .arg("1.2.0")
        .arg(&dist)
        .arg(&pem)
        .output()
        .unwrap();
    assert!(out.status.success(), "{}", text(&out));
    let manifest = std::fs::read_to_string(dist.join("clad-desktop.manifest")).unwrap();
    assert!(
        manifest.contains("file clad-local-1.2.0-linux-x86_64.tar.zst 7 ")
            && manifest.contains("file clad-pack-sim-1.2.0-linux-x86_64.tar.zst 7 "),
        "{manifest}"
    );
    {
        let mut s = server.served.lock().unwrap();
        for (file, path) in [
            ("clad-desktop.manifest", "latest/download/clad-desktop.manifest"),
            ("clad-desktop.manifest.sig", "latest/download/clad-desktop.manifest.sig"),
            ("clad-desktop-linux-x86_64", "download/v1.2.0/clad-desktop-linux-x86_64"),
        ] {
            s.files.insert(
                format!("/me/clad/releases/{path}"),
                std::fs::read(dist.join(file)).unwrap(),
            );
        }
    }
    let mut c = user.command(&user.installed());
    c.env("CLAD_DESKTOP_TEST_URL", &server.url)
        .env("CLAD_DESKTOP_TEST_REPO", "me/clad")
        .env("CLAD_DESKTOP_TEST_PUBKEY", hex(&public[public.len() - 32..]));
    let out = run(c.arg("--check-update"));
    assert!(out.status.success(), "{}", text(&out));
    assert_eq!(user.version(), "1.2.0");
}

// ---------------------------------------------------------------- install and uninstall

#[cfg(unix)]
#[test]
fn a_download_installs_itself_opens_and_is_removed_again() {
    let user = User::new("install");
    user.add_browser("chromium");
    let download = user.root.join("down loads");
    std::fs::create_dir(&download).unwrap();
    let download = download.join(ASSET);
    write_program(&download, &program("1.0.0"));

    // "double click": installs and opens
    let out = run(&mut user.command(&download));
    assert!(out.status.success(), "{}", text(&out));
    assert!(wait_for(|| user.starts().lines().count() == 1));
    let (base, starts) = (user.base(), user.starts());
    let url = url_path(&base.join("connect.html"));
    assert!(
        starts.starts_with(&format!("--app=file://{url}{OPENED}&servers=%7B")),
        "{starts}"
    );
    assert!(starts.contains(" --start-maximized"), "{starts}");
    assert!(
        starts.contains(&format!("--user-data-dir={}/profile", base.display())),
        "{starts}"
    );
    assert!(
        starts.contains(&format!("--class={} ", user.window_id()))
            && !starts.contains("gpu")
            && !starts.contains("sandbox"),
        "{starts}"
    );
    let entry_path = user.home().join(".local/share/applications/clad-desktop.desktop");
    let entry = std::fs::read_to_string(&entry_path).unwrap();
    let exe = user.installed().to_str().unwrap().replace('%', "%%");
    assert!(entry.contains(&format!("Exec=\"{exe}\"\n")), "{entry}");
    assert!(entry.contains(&format!("Exec=\"{exe}\" --switch-server\n")), "{entry}");
    assert!(
        entry.contains(&format!("StartupWMClass={}\n", user.window_id())),
        "{entry}"
    );
    assert!(std::path::Path::new(&format!("{}/clad.png", base.display())).exists());
    if let Ok(out) = std::process::Command::new("desktop-file-validate")
        .arg(&entry_path)
        .output()
    {
        assert!(out.status.success(), "{}", text(&out));
    }

    // the address is changed in the chooser (tests/local.rs); closing it changes nothing
    assert!(
        run(user
            .command(&user.installed())
            .env("CLAD_DESKTOP_TEST_GONE_MS", "1000")
            .arg("--change-address"))
        .status
        .success()
    );
    let chooser = user.starts().lines().nth(1).unwrap().to_string();
    assert!(
        chooser.contains("connect.html#go=http://127.0.0.1:") && chooser.contains("/profile "),
        "{chooser}"
    );

    // a second install keeps the profile and a newer program
    std::fs::create_dir_all(base.join("profile")).unwrap();
    std::fs::write(base.join("profile/saved"), "address").unwrap();
    assert!(run(user.command(&download).arg("--install")).status.success());
    assert!(base.join("profile/saved").exists());
    write_program(&download, &program("1.5.0"));
    assert!(run(user.command(&download).arg("--install")).status.success());
    assert_eq!(user.version(), "1.5.0");
    write_program(&download, &program("1.0.0"));
    assert!(run(&mut user.command(&download)).status.success());
    assert_eq!(user.version(), "1.5.0", "an old download must not downgrade");

    std::fs::write(base.join("not ours"), "").unwrap();
    // the update window's profile goes too; a link in it is not followed
    let outside = user.root.join("outside");
    std::fs::create_dir(&outside).unwrap();
    std::fs::write(outside.join("kept"), "").unwrap();
    std::fs::create_dir_all(base.join("popup-profile/Default")).unwrap();
    std::os::unix::fs::symlink(&outside, base.join("popup-profile/link")).unwrap();
    let out = run(user.command(&user.installed()).arg("--uninstall"));
    assert!(out.status.success() && text(&out).contains("profile"), "{}", text(&out));
    assert!(!entry_path.exists());
    let left: Vec<_> = std::fs::read_dir(&base)
        .unwrap()
        .map(|e| e.unwrap().file_name())
        .collect();
    assert_eq!(left, ["not ours"]);
    assert!(outside.join("kept").exists());
}

#[cfg(unix)]
#[test]
fn the_link_scheme_is_registered_and_taken_back() {
    let user = User::new("scheme");
    let calls = user.root.join("xdg.log");
    write_program(
        &user.root.join("bin/xdg-mime"),
        format!("#!/bin/sh\necho \"$*\" >> \"{}\"\n", calls.display()).as_bytes(),
    );
    user.install("1.0.0");
    let apps = user.home().join(".local/share/applications");
    let handler = apps.join("clad-desktop-url.desktop");
    let entry = std::fs::read_to_string(&handler).unwrap();
    let exe = user.installed().to_str().unwrap().replace('%', "%%");
    assert!(entry.contains(&format!("\nExec=\"{exe}\" --open-url %u\n")), "{entry}");
    assert!(entry.contains("\nNoDisplay=true\n"), "{entry}");
    assert!(entry.contains("\nMimeType=x-scheme-handler/clad-desktop;\n"), "{entry}");
    let called = std::fs::read_to_string(&calls).unwrap();
    assert_eq!(
        called,
        "default clad-desktop-url.desktop x-scheme-handler/clad-desktop\n"
    );

    // an update only replaces the program: the next start registers it, and only when something is missing
    std::fs::remove_file(&handler).unwrap();
    assert!(run(&mut user.command(&user.installed())).status.success());
    assert_eq!(std::fs::read_to_string(&handler).unwrap(), entry);
    assert!(run(&mut user.command(&user.installed())).status.success());
    assert_eq!(std::fs::read_to_string(&calls).unwrap().lines().count(), 2);
    // the connect page tells Clad which version of the app this is
    let page = std::fs::read_to_string(user.base().join("connect.html")).unwrap();
    assert!(page.contains("const APPV = '1.0.0';"));

    let config = user.home().join(".config");
    std::fs::create_dir_all(&config).unwrap();
    let list = config.join("mimeapps.list");
    std::fs::write(
        &list,
        "[Default Applications]\ntext/html=a.desktop\nx-scheme-handler/clad-desktop=clad-desktop-url.desktop\n",
    )
    .unwrap();
    assert!(run(user.command(&user.installed()).arg("--uninstall")).status.success());
    assert!(!handler.exists());
    assert_eq!(
        std::fs::read_to_string(&list).unwrap(),
        "[Default Applications]\ntext/html=a.desktop\n"
    );
}

#[cfg(unix)]
#[test]
fn without_a_browser_nothing_is_changed() {
    let user = User::new("nobrowser");
    let out = run(user.command(std::path::Path::new(BIN)).arg("--install"));
    assert!(
        !out.status.success() && text(&out).contains("Install one of them"),
        "{}",
        text(&out)
    );
    assert_eq!(std::fs::read_dir(user.home()).unwrap().count(), 0);
}

#[cfg(unix)]
#[test]
fn snap_and_flatpak_browsers_get_a_folder_they_can_read() {
    use std::os::unix::fs::PermissionsExt;
    // Ubuntu's chromium-browser wrapper is not a native browser: the snap is used, and its own folder
    let user = User::new("snap");
    let wrapper = user.add_browser("chromium-browser");
    std::fs::write(&wrapper, "#!/bin/sh\nexec /snap/bin/chromium \"$@\"\n").unwrap();
    let snap = user.root.join("snap/chromium");
    std::fs::copy(&wrapper, &snap).unwrap();
    std::fs::write(
        &snap,
        format!("#!/bin/sh\necho \"$*\" >> \"{}/starts.log\"\n", user.root.display()),
    )
    .unwrap();
    std::fs::set_permissions(&snap, std::fs::Permissions::from_mode(0o755)).unwrap();
    let out = run(&mut user.command(std::path::Path::new(BIN)));
    assert!(out.status.success(), "{}", text(&out));
    assert!(wait_for(|| !user.starts().is_empty()));
    let data = user.home().join("snap/chromium/common/clad-desktop");
    assert!(data.join("connect.html").exists());
    assert!(
        user.starts()
            .contains(&format!("--user-data-dir={}/profile", data.display())),
        "{}",
        user.starts()
    );
    // the earlier browser is gone and a native one appears: the profile moves along
    std::fs::create_dir_all(data.join("profile")).unwrap();
    std::fs::write(data.join("profile/saved"), "address").unwrap();
    std::fs::remove_file(&snap).unwrap();
    user.add_browser("google-chrome");
    assert!(run(user.command(&user.installed()).arg("--install")).status.success());
    assert!(user.base().join("profile/saved").exists() && !data.exists());

    let user = User::new("flatpak");
    let flatpak = user.add_browser("flatpak");
    std::fs::write(&flatpak, format!(
        "#!/bin/sh\n[ \"$1\" = info ] && {{ [ \"$2\" = org.chromium.Chromium ]; exit; }}\necho \"$*\" >> \"{}/starts.log\"\n",
        user.root.display()
    )).unwrap();
    assert!(run(&mut user.command(std::path::Path::new(BIN))).status.success());
    assert!(wait_for(|| !user.starts().is_empty()));
    let data = user.home().join(".var/app/org.chromium.Chromium/data/clad-desktop");
    assert!(data.join("connect.html").exists());
    assert!(
        user.starts().starts_with(
            "run --env=CHROME_WEB_APP_DESKTOP_ID_PREFIX=org.chromium.Chromium. org.chromium.Chromium --app=file://"
        ),
        "{}",
        user.starts()
    );
    std::fs::create_dir_all(data.join("popup-profile/Default")).unwrap();
    assert!(run(user.command(&user.installed()).arg("--uninstall")).status.success());
    assert!(!data.exists() && !user.base().exists());
}

#[cfg(unix)]
#[test]
fn the_desktop_file_follows_the_browser() {
    let user = User::new("desktop");
    let flatpak = user.add_browser("flatpak");
    std::fs::write(
        &flatpak,
        format!(
            "#!/bin/sh\n[ \"$1\" = info ] && {{ [ \"$2\" = com.brave.Browser ]; exit; }}\necho \"$*\" >> \"{}/starts.log\"\n",
            user.root.display()
        ),
    )
    .unwrap();
    let start = |program: &std::path::Path, arg: Option<&str>| {
        let before = user.starts().lines().count();
        let out = run(user.command(program).args(arg));
        assert!(out.status.success(), "{}", text(&out));
        if arg.is_none() {
            assert!(wait_for(|| user.starts().lines().count() > before));
        }
    };
    let apps = user.home().join(".local/share/applications");
    let names = || -> Vec<String> {
        let entries = std::fs::read_dir(&apps).unwrap();
        let names = entries.map(|e| e.unwrap().file_name().into_string().unwrap());
        // (the hidden one for clad-desktop: links: see the_link_scheme_is_registered_and_taken_back)
        names.filter(|n| n != "clad-desktop-url.desktop").collect()
    };
    let data = user.home().join(".var/app/com.brave.Browser/data/clad-desktop");
    let id = format!(
        "com.brave.Browser.brave-_{}-Default",
        url_path(&data.join("connect.html")).replace('/', "_")
    );
    let flat = apps.join(format!("{id}.desktop"));

    // flatpak: the file's name, StartupWMClass, --class and --env belong together
    start(std::path::Path::new(BIN), None);
    let started = user.starts();
    assert!(
        started.starts_with("run --env=CHROME_WEB_APP_DESKTOP_ID_PREFIX=com.brave.Browser. com.brave.Browser --app="),
        "{started}"
    );
    assert!(started.contains(&format!(" --class={id} ")), "{started}");
    assert_eq!(names(), [format!("{id}.desktop")]);
    let good = std::fs::read_to_string(&flat).unwrap();
    assert!(good.contains(&format!("\nStartupWMClass={id}\n")), "{good}");

    // what 1.0.2 wrote is replaced at a plain start
    let old = good.replace(&format!("StartupWMClass={id}"), "StartupWMClass=clad-desktop");
    let usual = apps.join("clad-desktop.desktop");
    std::fs::remove_file(&flat).unwrap();
    std::fs::write(&usual, &old).unwrap();
    start(&user.installed(), None);
    assert_eq!(names(), [format!("{id}.desktop")]);
    assert_eq!(std::fs::read_to_string(&flat).unwrap(), good);

    // one the user removed stays away; --install writes it
    std::fs::remove_file(&flat).unwrap();
    start(&user.installed(), None);
    assert!(names().is_empty(), "{:?}", names());
    start(&user.installed(), Some("--install"));
    assert_eq!(names(), [format!("{id}.desktop")]);

    // the browser changes from flatpak to native, and back
    std::fs::remove_file(&flatpak).unwrap();
    let chromium = user.add_browser("chromium");
    start(&user.installed(), None);
    assert_eq!(names(), ["clad-desktop.desktop"]);
    let native = std::fs::read_to_string(&usual).unwrap();
    assert!(
        native.contains(&format!("\nStartupWMClass={}\n", user.window_id())),
        "{native}"
    );
    // a native 1.0.2 file too
    std::fs::write(&usual, native.replace(&user.window_id(), "clad-desktop")).unwrap();
    start(&user.installed(), None);
    assert_eq!(std::fs::read_to_string(&usual).unwrap(), native);
    std::fs::remove_file(chromium).unwrap();
    std::fs::write(
        &flatpak,
        "#!/bin/sh\n[ \"$1\" != info ] || [ \"$2\" = com.brave.Browser ]\n",
    )
    .unwrap();
    std::fs::set_permissions(&flatpak, std::os::unix::fs::PermissionsExt::from_mode(0o755)).unwrap();
    assert!(run(&mut user.command(&user.installed())).status.success());
    assert_eq!(names(), [format!("{id}.desktop")]);

    // uninstall removes both names
    std::fs::write(&usual, old).unwrap();
    start(&user.installed(), Some("--uninstall"));
    assert!(names().is_empty(), "{:?}", names());
}

/// A process with this among its arguments, as a running browser has its profile. It waits until it is dropped.
#[cfg(unix)]
struct Running(std::process::Child);

#[cfg(unix)]
impl Running {
    fn with(argument: &str) -> Running {
        let mut c = std::process::Command::new("sh");
        c.args(["-c", "read line", "sh", argument])
            .stdin(std::process::Stdio::piped());
        Running(c.spawn().unwrap())
    }
}

#[cfg(unix)]
impl Drop for Running {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

#[cfg(unix)]
#[test]
fn the_profile_allows_downloads_and_gets_the_gtk_look_once_and_only_when_unused() {
    let user = User::new("look");
    user.add_browser("chromium");
    let profile = user.base().join("profile");
    let file = profile.join("Default/Preferences");
    let marker = user.base().join("gtk-look");
    let raw = || std::fs::read_to_string(&file).unwrap();
    let read = || besides_quiet(&raw());
    let start = |program: &std::path::Path| {
        let out = run(&mut user.command(program));
        assert!(out.status.success() && text(&out).is_empty(), "{}", text(&out));
    };
    let allowed = r#""content_settings":{"exceptions":{"automatic_downloads":{"http://*,*":{"setting":1}},"mixed_script":{"http://*,*":{"setting":1}}}}"#;
    // the saved server's links (tests/local.rs has more of them), and where there is a This PC, its own Clad
    let own = if cfg!(all(target_os = "linux", target_arch = "x86_64")) {
        r#","http://127.0.0.1""#
    } else {
        ""
    };
    let handler = format!(
        r#""protocol_handler":{{"allowed_origin_protocol_pairs":{{"{SAVED}":{{"bambustudio":true,"clad-desktop":true}}}},"policy":{{"auto_launch_protocols_from_origins":[{{"allowed_origins":["{SAVED}"{own}],"protocol":"bambustudio"}},{{"allowed_origins":["{SAVED}"{own}],"protocol":"clad-desktop"}}]}}}}"#
    );
    let downloads = format!(r#""profile":{{{allowed}}},{handler}"#);
    let no_question = r#""download":{"prompt_for_download":false}"#;

    // a new profile has all of them before the first start
    start(std::path::Path::new(BIN));
    assert_eq!(
        read(),
        format!(
            r#"{{"browser":{{"custom_chrome_frame":true}},{no_question},"extensions":{{"theme":{{"system_theme":1}}}},{downloads}}}"#
        )
    );
    // a profile that had the look before gets the download setting; a theme the user picked stays
    std::fs::write(
        &file,
        r#"{"extensions":{"theme":{"system_theme":0}},"profile":{"name":"x"}}"#,
    )
    .unwrap();
    start(&user.installed());
    assert_eq!(
        read(),
        format!(
            r#"{{{no_question},"extensions":{{"theme":{{"system_theme":0}}}},"profile":{{{allowed},"name":"x"}},{handler}}}"#
        )
    );
    // once they are there, the file is not written again, and values the user set stay
    for kept in [
        format!("{{ {no_question},{downloads} }}"),
        format!(
            "{{ {},{} }}",
            no_question.replace("false", "true"),
            downloads.replace(":1}", ":2}")
        ),
    ] {
        std::fs::write(&file, &kept).unwrap();
        start(&user.installed());
        assert_eq!(read(), besides_quiet(&kept));
        // (written by hand, with a space the launcher would not leave)
        let spaced = raw().replacen('{', "{ ", 1);
        std::fs::write(&file, &spaced).unwrap();
        start(&user.installed());
        assert_eq!(raw(), spaced);
    }

    // an existing profile keeps its other settings (and numbers as they were)
    std::fs::remove_file(&marker).unwrap();
    std::fs::write(
        &file,
        r#"{"browser":{"custom_chrome_frame":false,"other":[1,"a"]},"extensions":{"theme":{"id":"x"}},"n":1.3442700665858088e16}"#,
    )
    .unwrap();
    // in use (the lock and a process with this profile): left alone, and tried again at the next start
    let lock = profile.join("SingletonLock");
    std::os::unix::fs::symlink("somewhere-1", &lock).unwrap();
    let before = raw();
    let told = user.base().join("told-restart");
    let ours = format!("--user-data-dir={}", profile.display());
    // as its own argument, and in one with the others, as Chromium's processes have it
    for argument in [ours.clone(), format!("browser --type=renderer {ours} --lang=en")] {
        let _browser = Running::with(&argument);
        start_in_use(&user);
        assert_eq!(raw(), before, "{argument}");
        assert!(!marker.exists());
    }
    // the user was asked to start Clad again, and is not asked twice on one day
    let asked = std::fs::read_to_string(&told).unwrap();
    std::fs::write(&told, format!("{}", asked.parse::<u64>().unwrap() - 100)).unwrap();
    let earlier = std::fs::read_to_string(&told).unwrap();
    {
        let _browser = Running::with(&ours);
        start_in_use(&user);
        assert_eq!(std::fs::read_to_string(&told).unwrap(), earlier);
        // nothing to ask when the running browser has the setting
        std::fs::remove_file(&told).unwrap();
        std::fs::write(&file, format!("{{{downloads}}}")).unwrap();
        start_in_use(&user);
        assert!(!told.exists());
        std::fs::write(&file, &before).unwrap();
    }
    // a lock left over from a crash does not block, nor does a browser with another profile
    let others = [
        format!("{ours}-other"),
        format!("{ours}/inner"),
        format!("{ours} 2"),
        format!("browser {ours}2 --lang=en"),
        "--user-data-dir=/somewhere/else".to_string(),
    ];
    let _others: Vec<Running> = others.iter().map(|a| Running::with(a)).collect();
    start(&user.installed());
    assert!(std::fs::symlink_metadata(&lock).is_ok(), "the lock is the browser's");
    assert!(!told.exists());
    assert_eq!(
        read(),
        format!(
            r#"{{"browser":{{"custom_chrome_frame":true,"other":[1,"a"]}},{no_question},"extensions":{{"theme":{{"id":"x","system_theme":1}}}},"n":1.3442700665858088e+16,{downloads}}}"#
        )
    );
    std::fs::remove_file(&lock).unwrap();
    assert_eq!(
        std::fs::read_dir(profile.join("Default")).unwrap().count(),
        1,
        "no temporary file is left"
    );

    // a file that cannot be understood is left alone, and the start goes on
    std::fs::remove_file(&marker).unwrap();
    for broken in ["{\"extensions\":", "[1]", r#"{"extensions":5}"#] {
        std::fs::write(&file, broken).unwrap();
        start(&user.installed());
        assert_eq!(raw(), broken);
        assert!(!marker.exists());
    }
    assert!(wait_for(|| user.starts().lines().count() == 14), "{}", user.starts());

    assert!(run(user.command(&user.installed()).arg("--uninstall")).status.success());
    assert!(!user.base().exists());
}

/// The preferences without what keeps the browser's popups away (prefs.rs has the tests of that).
#[cfg(unix)]
fn besides_quiet(text: &str) -> String {
    let Ok(mut all) = serde_json::from_str::<serde_json::Value>(text) else {
        return text.to_string();
    };
    let drop = |at: &mut serde_json::Value, names: &[&str]| {
        if let Some(map) = at.as_object_mut() {
            for name in names {
                map.remove(*name);
            }
        }
    };
    drop(
        &mut all,
        &[
            "credentials_enable_service",
            "credentials_enable_autosignin",
            "translate",
            "autofill",
        ],
    );
    drop(&mut all, &["download_bubble", "signin", "custom_handlers"]);
    if let Some(profile) = all.get_mut("profile") {
        drop(
            profile,
            &[
                "password_manager_enabled",
                "password_manager_leak_detection",
                "exit_type",
            ],
        );
        drop(profile, &["exited_cleanly", "default_content_setting_values"]);
        if let Some(exceptions) = profile.pointer_mut("/content_settings/exceptions") {
            drop(exceptions, &["clipboard"]);
        }
    }
    all.to_string()
}

/// A start while a browser has the profile: the launcher stays as long as that is so, so it is ended here.
#[cfg(unix)]
fn start_in_use(user: &User) {
    let before = user.starts().lines().count();
    let mut launcher = user.command(&user.installed()).spawn().unwrap();
    assert!(wait_for(|| user.starts().lines().count() > before), "{}", user.starts());
    let _ = launcher.kill();
    let _ = launcher.wait();
}

#[cfg(windows)]
#[test]
fn a_download_installs_itself_and_is_removed_again() {
    let user = User::new("install");
    let download = user.root.join(ASSET);
    write_program(&download, &program("1.0.0"));
    assert!(run(&mut user.command(&download)).status.success());
    assert!(user.installed().exists() && user.base().join("connect.html").exists());
    let links = [
        user.home().join("Programs/Clad.lnk"),
        user.home().join("Programs/Clad - change address.lnk"),
        user.home().join("Desktop/Clad.lnk"),
    ];
    assert!(links.iter().all(|l| l.exists()));
    let profile = user.base().join("profile");
    let preferences = profile.join("Default/Preferences");
    let new = std::fs::read_to_string(&preferences).unwrap();
    for key in ["mixed_script", "automatic_downloads", r#""prompt_for_download":false"#] {
        assert!(new.contains(key), "{new}");
    }
    // in use (the lockfile is held): left alone; a leftover one does not block
    std::fs::write(&preferences, "{}").unwrap();
    let held =
        std::os::windows::fs::OpenOptionsExt::share_mode(std::fs::OpenOptions::new().write(true).create(true), 0)
            .open(profile.join("lockfile"))
            .unwrap();
    // (the launcher stays as long as the profile is in use: it is ended here)
    let mut launcher = user.command(&user.installed()).spawn().unwrap();
    std::thread::sleep(Duration::from_secs(2));
    let _ = launcher.kill();
    let _ = launcher.wait();
    assert_eq!(std::fs::read_to_string(&preferences).unwrap(), "{}");
    drop(held);
    assert!(run(&mut user.command(&user.installed())).status.success());
    assert!(std::fs::read_to_string(&preferences).unwrap().contains("mixed_script"));
    assert!(run(user.command(&download).arg("--install")).status.success());
    assert!(run(user.command(&user.installed()).arg("--uninstall")).status.success());
    assert!(links.iter().all(|l| !l.exists()));
    assert!(
        wait_for(|| !user.installed().exists()),
        "the program removes itself a moment later"
    );
}

/// Starts `program` as in a GNOME session with Xwayland, and returns how the browser was started.
#[cfg(unix)]
fn start_in(user: &User, program: &std::path::Path, desktop: &str, display: Option<&str>) -> String {
    let before = user.starts().lines().count();
    let mut c = user.command(program);
    c.env("XDG_CURRENT_DESKTOP", desktop);
    if let Some(display) = display {
        c.env("DISPLAY", display);
    }
    let out = run(&mut c);
    assert!(out.status.success() && text(&out).is_empty(), "{}", text(&out));
    assert!(wait_for(|| user.starts().lines().count() > before));
    user.starts().lines().last().unwrap().to_string()
}

#[cfg(unix)]
#[test]
fn an_older_browser_on_gnome_gets_the_system_title_bar() {
    let brave = "echo 'Brave Browser 159.1.101.68 unknown'";
    let check = |user: &User, data: std::path::PathBuf, line: String, system: bool, case: &str| {
        assert_eq!(line.contains(" --ozone-platform=x11"), system, "{case}: {line}");
        assert!(line.contains(" --start-maximized"), "{case}: {line}");
        let prefs = std::fs::read_to_string(data.join("profile/Default/Preferences")).unwrap();
        let frame = format!("\"custom_chrome_frame\":{}", !system);
        assert!(prefs.contains(&frame), "{case}: {prefs}");
        let marker = std::fs::read_to_string(user.base().join("gtk-look")).unwrap();
        assert_eq!(marker.ends_with("\nsystem"), system, "{case}: {marker}");
    };
    for (case, name, version, desktop, display, system) in [
        ("159", "brave-browser", brave, "GNOME", Some(":0"), true),
        (
            "ubuntu",
            "chromium",
            "echo 'Chromium 159.0'",
            "ubuntu:gnome",
            Some(":0"),
            true,
        ),
        (
            "160",
            "chromium",
            "echo 'Chromium 160.0.1.2'",
            "GNOME",
            Some(":0"),
            false,
        ),
        ("KDE", "brave-browser", brave, "KDE", Some(":0"), false),
        ("no display", "brave-browser", brave, "GNOME", None, false),
        ("empty display", "brave-browser", brave, "GNOME", Some(""), false),
        (
            "vivaldi",
            "vivaldi",
            "echo 'Vivaldi 7.5.1 stable'",
            "GNOME",
            Some(":0"),
            false,
        ),
        (
            "no number",
            "chromium",
            "echo 'Chromium unknown'",
            "GNOME",
            Some(":0"),
            false,
        ),
        (
            "failure",
            "chromium",
            "echo 'Chromium 159.0'; exit 1",
            "GNOME",
            Some(":0"),
            false,
        ),
    ] {
        let user = User::new("frame");
        user.add_browser_saying(name, version);
        let line = start_in(&user, std::path::Path::new(BIN), desktop, display);
        check(&user, user.base(), line, system, case);
        let asked = std::fs::read_to_string(user.root.join("versions.log")).unwrap_or_default();
        assert!(asked.lines().count() <= 1, "{case}: asked more than once");
    }

    // a flatpak browser stays as it was, whatever its version
    let user = User::new("frame-flatpak");
    let flatpak = user.add_browser("flatpak");
    std::fs::write(
        &flatpak,
        format!(
            "#!/bin/sh\n[ \"$1\" = info ] && {{ [ \"$2\" = com.brave.Browser ]; exit; }}\n\
             [ \"$1\" = --version ] && {{ echo 'Brave 159.0'; exit; }}\necho \"$*\" >> \"{}/starts.log\"\n",
            user.root.display()
        ),
    )
    .unwrap();
    let line = start_in(&user, std::path::Path::new(BIN), "GNOME", Some(":0"));
    let data = user.home().join(".var/app/com.brave.Browser/data/clad-desktop");
    check(&user, data, line, false, "flatpak");
}

#[cfg(unix)]
#[test]
fn the_title_bar_follows_the_browser_version_and_otherwise_stays() {
    let user = User::new("frame-change");
    user.add_browser_saying("chromium", "echo 'Chromium 159.0'");
    let profile = user.base().join("profile");
    let file = profile.join("Default/Preferences");
    let marker = user.base().join("gtk-look");
    let normal = profile.to_str().unwrap().to_string();
    let system = format!("{normal}\nsystem");
    let look = |custom: bool, theme: u8| {
        format!(
            r#"{{"browser":{{"custom_chrome_frame":{custom}}},"extensions":{{"theme":{{"system_theme":{theme}}}}}}}"#
        )
    };
    let start = |program: &std::path::Path| {
        start_in(&user, program, "GNOME", Some(":0"));
        let prefs: serde_json::Value = serde_json::from_slice(&std::fs::read(&file).unwrap()).unwrap();
        (
            prefs["browser"]["custom_chrome_frame"].as_bool().unwrap(),
            prefs["extensions"]["theme"]["system_theme"].as_u64().unwrap(),
            std::fs::read_to_string(&marker).unwrap(),
        )
    };
    // a profile as 1.0.4 left it, with a theme the user picked since
    std::fs::create_dir_all(file.parent().unwrap()).unwrap();
    std::fs::create_dir_all(user.base()).unwrap();
    std::fs::write(&file, look(true, 0)).unwrap();
    std::fs::write(&marker, &normal).unwrap();
    assert_eq!(start(std::path::Path::new(BIN)), (false, 0, system.clone()));
    // the user's own choice stays while the look is the same
    std::fs::write(&file, look(true, 2)).unwrap();
    assert_eq!(start(&user.installed()), (true, 2, system.clone()));
    // the browser is updated: back to its own header bar, once
    user.add_browser_saying("chromium", "echo 'Chromium 160.0'");
    std::fs::write(&file, look(false, 2)).unwrap();
    assert_eq!(start(&user.installed()), (true, 2, normal.clone()));
    std::fs::write(&file, look(false, 2)).unwrap();
    assert_eq!(start(&user.installed()), (false, 2, normal));
}

#[cfg(unix)]
#[test]
fn the_update_window_has_a_new_profile_of_its_own() {
    use std::os::unix::fs::PermissionsExt;
    let (user, server, key) = newer("popup-profile");
    user.add_browser_saying("chromium", "echo 'Chromium 159.0'");
    let (profile, popup) = (user.base().join("profile"), user.base().join("popup-profile"));
    std::fs::create_dir_all(&profile).unwrap();
    let state = r#"{"brave":{"p3a":{"notice_acknowledged":true},"other":1},"secret":2}"#;
    std::fs::write(profile.join("Local State"), state).unwrap();
    std::fs::create_dir_all(popup.join("Default")).unwrap();
    std::fs::write(popup.join("old"), "").unwrap();

    let mut c = spawn_command(&server, &user, &key);
    c.env("XDG_CURRENT_DESKTOP", "GNOME").env("DISPLAY", ":0");
    let child = c.spawn().unwrap();
    assert!(wait_for(|| !popups(&user).is_empty()), "{}", user.starts());
    let line = popups(&user).pop().unwrap();
    assert!(
        line.contains("/popup-profile ") && line.contains(" --ozone-platform=x11") && !line.contains("maximized"),
        "{line}"
    );
    assert!(!popup.join("old").exists());
    let file = popup.join("Local State");
    assert_eq!(
        std::fs::read_to_string(&file).unwrap(),
        r#"{"brave":{"p3a":{"notice_acknowledged":true}}}"#
    );
    assert_eq!(std::fs::metadata(&file).unwrap().permissions().mode() & 0o777, 0o600);
    let prefs = |dir: &std::path::Path| std::fs::read_to_string(dir.join("Default/Preferences")).unwrap();
    // the app's profile also allows the saved server's links; the update window needs none
    let mut app: serde_json::Value = serde_json::from_str(&prefs(&profile)).unwrap();
    assert!(app.as_object_mut().unwrap().remove("protocol_handler").is_some());
    let exceptions = app.pointer_mut("/profile/content_settings/exceptions").unwrap();
    assert!(exceptions.as_object_mut().unwrap().remove("clipboard").is_some());
    assert_eq!(serde_json::from_str::<serde_json::Value>(&prefs(&popup)).unwrap(), app);
    // (its browser does not stay after the last window)
    let mut kept: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(profile.join("Local State")).unwrap()).unwrap();
    let background = kept.as_object_mut().unwrap().remove("background_mode");
    assert_eq!(background, Some(serde_json::json!({"enabled": false})));
    assert_eq!(kept, serde_json::from_str::<serde_json::Value>(state).unwrap());
    assert_eq!(
        std::fs::read_to_string(user.base().join("gtk-look")).unwrap(),
        format!("{}\nsystem", profile.display())
    );
    let mut child = child;
    assert!(wait_for_child(&mut child));
}

// ---------------------------------------------------------------- Settings' Update button (contract 49)

/// A launcher whose window stays open while the file "window" exists, on a saved server that answers. `release` is
/// published; the popup was answered with Later, so the check only notes what it sees.
#[cfg(target_os = "linux")]
struct Open {
    user: User,
    server: Server,
    key: Ed25519KeyPair,
    launcher: std::process::Child,
}

#[cfg(target_os = "linux")]
impl Drop for Open {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(self.user.root.join("window"));
        let _ = self.launcher.kill();
        let _ = self.launcher.wait();
        // (a launcher that took over ends once its window is gone)
        wait_for(|| !self.user.base().join("local-control").exists());
    }
}

/// An installed 1.0.0, a browser that stays, and one saved server: the release server, which also is a Clad by its /healthz.
#[cfg(target_os = "linux")]
fn staying(name: &str, release: &str, program: &[u8]) -> (User, Server, Ed25519KeyPair) {
    let (user, server, key) = (User::new(name), Server::start(), key());
    user.install("1.0.0");
    server.publish(&key, release, program);
    server
        .served
        .lock()
        .unwrap()
        .files
        .insert("/healthz".into(), b"{\"ok\":true}".to_vec());
    let url = &server.url;
    std::fs::write(
        user.base().join("servers.json"),
        format!(r#"{{"servers":[{{"name":"","url":"{url}"}}],"last":"{url}"}}"#),
    )
    .unwrap();
    let (root, log) = (user.root.display(), user.root.join("starts.log"));
    std::fs::write(
        user.root.join("bin/chromium"),
        format!(
            "#!/bin/sh\n[ \"$1\" = --version ] && {{ echo 'Chromium 161.0'; exit; }}\nprintf '%s\\n' \"$*\" >> \"{}\"\n\
             case \"$*\" in */profile\\ *)\n  data=${{*#*--user-data-dir=}}; data=\"${{data%% --class=*}}\"\n  \
             /bin/mkdir -p \"$data\"; : > \"$data/SingletonLock\"\n  \
             while [ -e \"{root}/window\" ]; do /bin/sleep 0.05; done; /bin/rm -f \"$data/SingletonLock\";;\nesac\n",
            log.display()
        ),
    )
    .unwrap();
    std::fs::write(user.root.join("window"), "").unwrap();
    age(&user, "later", 60);
    (user, server, key)
}

#[cfg(target_os = "linux")]
fn launch(user: User, server: Server, key: Ed25519KeyPair) -> Open {
    let mut c = server.command(&user, &key);
    c.env("CLAD_DESKTOP_TEST_GONE_MS", "1500")
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null());
    let launcher = c.spawn().unwrap();
    Open {
        user,
        server,
        key,
        launcher,
    }
}

/// The launcher's page, as (host, path).
#[cfg(target_os = "linux")]
fn door(user: &User) -> Option<(String, String)> {
    let url = std::fs::read_to_string(user.base().join("local-control")).ok()?;
    let url = url.strip_prefix("http://")?;
    let (host, path) = url.split_at(url.find('/')?);
    Some((host.to_string(), path.to_string()))
}

#[cfg(target_os = "linux")]
fn post_page((host, path): &(String, String), what: &str) -> u16 {
    let origin = format!("http://{host}");
    let headers = [("Host", host.as_str()), ("Origin", &origin)];
    request(host, "POST", &format!("{path}{what}"), &headers).0
}

/// Polls like the page until the state is `name`.
#[cfg(target_os = "linux")]
fn page_until((host, path): &(String, String), name: &str) -> String {
    for _ in 0..100 {
        let body = request(host, "GET", &format!("{path}state?seen=0"), &[("Host", host)]).1;
        if body.contains(&format!("\"state\":\"{name}\"")) {
            return body;
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    panic!("the launcher's page never showed {name}");
}

/// The launcher is up, its window is open and the check has noted `version`.
#[cfg(target_os = "linux")]
fn ready(open: &Open, version: &str) -> (String, String) {
    let note = open.user.base().join("update-available");
    assert!(wait_for(|| {
        std::fs::read_to_string(&note).is_ok_and(|v| v == version) && door(&open.user).is_some()
    }));
    door(&open.user).unwrap()
}

/// The list handed to the Settings page at the last start, still percent-encoded.
#[cfg(target_os = "linux")]
fn handed(user: &User) -> String {
    let starts = user.starts();
    let line = starts.lines().rfind(|l| l.contains("/connect.html#")).unwrap();
    line.split_once("servers=")
        .unwrap()
        .1
        .split(' ')
        .next()
        .unwrap()
        .to_string()
}

#[cfg(target_os = "linux")]
#[test]
fn the_settings_page_is_told_of_a_newer_release_only() {
    let (user, server, key) = newer("told");
    user.saved_server();
    let start = |user: &User| {
        let out = run(spawn_command(&server, user, &key).env("CLAD_DESKTOP_TEST_GRACE_MS", "300"));
        assert!(out.status.success(), "{}", text(&out));
        handed(user)
    };
    let note = user.base().join("update-available");
    let told = |version: &str| format!("%22update%22%3A%22{version}%22");
    age(&user, "later", 60); // no popup: the button is there all the same
    assert!(
        !start(&user).contains("%22update%22"),
        "nothing is known before the first check"
    );
    assert_eq!(std::fs::read_to_string(&note).unwrap(), "1.2.0");
    assert!(start(&user).contains(&told("1.2.0")));
    assert!(popups(&user).is_empty());
    // offline: the note stays
    age(&user, "last-look", 2 * 3600);
    let out = run(spawn_command(&server, &user, &key).env("CLAD_DESKTOP_TEST_URL", "http://127.0.0.1:1"));
    assert!(
        out.status.success() && handed(&user).contains(&told("1.2.0")),
        "{}",
        text(&out)
    );
    // not newer any more: gone from the next start
    for version in ["1.0.0", "0.9.0"] {
        std::fs::write(&note, "1.2.0").unwrap();
        server.publish(&key, version, &program(version));
        age(&user, "last-look", 2 * 3600);
        start(&user);
        assert!(!note.exists(), "{version}");
        assert!(!start(&user).contains("%22update%22"));
    }
    // and a note that this program is not older than says nothing
    std::fs::write(&note, "1.0.0").unwrap();
    assert!(!start(&user).contains("%22update%22"));
}

#[cfg(target_os = "linux")]
#[test]
fn the_update_button_installs_and_the_new_program_takes_over_the_window() {
    let (user, server, key) = staying("button", "1.2.0", &program("1.2.0"));
    let mut open = launch(user, server, key);
    let old = ready(&open, "1.2.0");
    let url = open.server.url.clone();
    assert_eq!(downloads(&open.server), 0);
    // only the launcher's own page may ask
    let headers = [("Host", old.0.as_str()), ("Origin", url.as_str())];
    assert_eq!(
        request(&old.0, "POST", &format!("{}update?url={url}", old.1), &headers).0,
        403
    );
    assert_eq!(post_page(&old, &format!("update?url={url}")), 204);
    let go = page_until(&old, "go");
    assert_eq!(open.user.version(), "1.2.0");
    assert!(open.user.installed().with_extension("old").exists());
    assert!(wait_for_child(&mut open.launcher), "the old launcher stayed");
    let new = door(&open.user).unwrap();
    assert_ne!(new, old);
    assert!(go.contains(&format!("http://{}{}?to={url}", new.0, new.1)), "{go}");
    // the window arrives there, and is sent on to the server it was on
    assert_eq!(post_page(&new, &format!("to?url={url}")), 204);
    let go = page_until(&new, "go");
    assert!(go.contains(&format!("{url}/?app=1&appv=1.2.0")), "{go}");
    assert!(!go.contains("%22update%22"), "{go}");
    let starts = open.user.starts();
    assert_eq!(starts.lines().count(), 1, "another window: {starts}");
    std::thread::sleep(Duration::from_millis(1000));
    assert!(door(&open.user).is_some(), "the launcher left the open window");
    std::fs::remove_file(open.user.root.join("window")).unwrap();
    assert!(
        wait_for(|| door(&open.user).is_none()),
        "the launcher stayed without a window"
    );
}

#[cfg(target_os = "linux")]
#[test]
fn the_update_button_refuses_a_bad_signature_and_goes_back() {
    let (user, server, key) = staying("button-signature", "1.2.0", &program("1.2.0"));
    let open = launch(user, server, key);
    let page = ready(&open, "1.2.0");
    let url = open.server.url.clone();
    open.server.publish(&self::key(), "1.2.0", &program("1.2.0"));
    assert_eq!(post_page(&page, &format!("update?url={url}")), 204);
    let error = page_until(&page, "error");
    assert!(
        error.contains("not signed with the right key") && error.contains("\"Back\""),
        "{error}"
    );
    untouched(&open.user);
    assert_eq!(downloads(&open.server), 0);
    assert_eq!(post_page(&page, "retry"), 204);
    let go = page_until(&page, "go");
    assert!(go.contains(&format!("{url}/?app=1&appv=1.0.0")), "{go}");
    assert!(open.key.public_key().as_ref() != self::key().public_key().as_ref());
}

#[cfg(target_os = "linux")]
#[test]
fn a_restart_that_fails_says_to_restart_clad() {
    // says its version, and nothing else
    let broken = b"#!/bin/sh\n[ \"$1\" = --version ] && { echo 'clad-desktop 1.2.0'; exit; }\nexit 1\n";
    let (user, server, key) = staying("button-restart", "1.2.0", broken);
    let open = launch(user, server, key);
    let page = ready(&open, "1.2.0");
    assert_eq!(post_page(&page, &format!("update?url={}", open.server.url)), 204);
    let error = page_until(&page, "error");
    assert!(error.contains("Restart Clad to finish."), "{error}");
    assert_eq!(std::fs::read(open.user.installed()).unwrap(), broken);
}

#[cfg(target_os = "linux")]
#[test]
fn without_a_known_update_the_launcher_installs_nothing() {
    let (user, server, key) = staying("button-unknown", "1.0.0", &program("1.0.0"));
    let open = launch(user, server, key);
    assert!(wait_for(
        || open.user.base().join("last-look").exists() && door(&open.user).is_some()
    ));
    let page = door(&open.user).unwrap();
    let url = open.server.url.clone();
    // a newer one appears, not yet seen by a check: any page with the address may send the window here
    open.server.publish(&open.key, "1.2.0", &program("1.2.0"));
    std::thread::sleep(Duration::from_millis(500));
    assert_eq!(post_page(&page, &format!("update?url={url}")), 204);
    let go = page_until(&page, "go");
    assert!(go.contains(&format!("{url}/?app=1&appv=1.0.0")), "{go}");
    untouched(&open.user);
    assert_eq!(downloads(&open.server), 0);
}
