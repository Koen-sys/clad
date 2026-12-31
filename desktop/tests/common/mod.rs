//! A temporary user (HOME with spaces), a fake browser, a fake GitHub release server and a throwaway signing key.
#![allow(dead_code)]
use std::collections::HashMap;
use std::io::{BufRead, BufReader, Write};
use std::net::TcpListener;
use std::path::{Path, PathBuf};
use std::process::{Command, Output, Stdio};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use ring::rand::SystemRandom;
use ring::signature::{Ed25519KeyPair, KeyPair};

pub const SAVED: &str = "http://192.168.1.20:8801";
/// What follows connect.html in the address of a start on SAVED.
pub const OPENED: &str = "#open=http%3A%2F%2F192.168.1.20%3A8801&name=192.168.1.20";

pub const BIN: &str = env!("CARGO_BIN_EXE_clad-desktop");
pub const ASSET: &str = if cfg!(windows) {
    "clad-desktop-windows-x86_64.exe"
} else {
    "clad-desktop-linux-x86_64"
};

pub fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

/// A test folder's path as it is in a file:// URL.
pub fn url_path(path: &Path) -> String {
    path.to_str().unwrap().replace('%', "%25").replace(' ', "%20")
}

pub fn key() -> Ed25519KeyPair {
    let pkcs8 = Ed25519KeyPair::generate_pkcs8(&SystemRandom::new()).unwrap();
    Ed25519KeyPair::from_pkcs8(pkcs8.as_ref()).unwrap()
}

/// The built program with a line appended that makes it report another version.
pub fn program(version: &str) -> Vec<u8> {
    let mut bytes = std::fs::read(BIN).unwrap();
    bytes.extend_from_slice(format!("\nCLAD-TEST-VERSION:{version}\n").as_bytes());
    bytes
}

pub struct User {
    pub root: PathBuf,
}

impl User {
    pub fn new(name: &str) -> User {
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let root = std::env::temp_dir().join(format!("clad test {name} 100% {nanos}"));
        std::fs::create_dir_all(root.join("home dir")).unwrap();
        std::fs::create_dir_all(root.join("bin")).unwrap();
        std::fs::create_dir_all(root.join("snap")).unwrap();
        let user = User { root };
        // (Windows has no add_browser that could do it)
        #[cfg(windows)]
        user.saved_server();
        user
    }

    /// A server in the list, used last: a start opens it without the chooser.
    pub fn saved_server(&self) {
        let list = self.base().join("servers.json");
        if !list.exists() {
            std::fs::create_dir_all(self.base()).unwrap();
            let text = format!(r#"{{"servers":[{{"name":"","url":"{SAVED}"}}],"last":"{SAVED}"}}"#);
            std::fs::write(list, text).unwrap();
        }
    }

    pub fn home(&self) -> PathBuf {
        self.root.join("home dir")
    }

    /// The folder of the installed program.
    pub fn base(&self) -> PathBuf {
        if cfg!(windows) {
            self.home().join("Local").join("CladDesktop")
        } else {
            self.home().join(".local/share/clad-desktop")
        }
    }

    pub fn installed(&self) -> PathBuf {
        self.base().join(if cfg!(windows) {
            "clad-desktop.exe"
        } else {
            "clad-desktop"
        })
    }

    pub fn starts(&self) -> String {
        std::fs::read_to_string(self.root.join("starts.log")).unwrap_or_default()
    }

    /// A browser on PATH that only writes down how it was started.
    #[cfg(unix)]
    pub fn add_browser(&self, name: &str) -> PathBuf {
        self.add_browser_saying(name, "echo 'Chromium 161.0.1.2 '")
    }

    /// The same, running `version` when asked for its version (noted apart, not as a start).
    #[cfg(unix)]
    pub fn add_browser_saying(&self, name: &str, version: &str) -> PathBuf {
        use std::os::unix::fs::PermissionsExt;
        let path = self.root.join("bin").join(name);
        let log = self.root.join("starts.log");
        std::fs::write(
            &path,
            format!(
                "#!/bin/sh\nif [ \"$1\" = --version ]; then echo >> \"{}\"; {version}; exit; fi\nprintf '%s\\n' \"$*\" >> \"{}\"\n",
                self.root.join("versions.log").display(),
                log.display()
            ),
        )
        .unwrap();
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o755)).unwrap();
        // these tests are about connecting to a server: the user has chosen "Web" (local mode: tests/local.rs)
        if cfg!(target_os = "linux") && !self.base().join("mode").exists() {
            std::fs::create_dir_all(self.base()).unwrap();
            std::fs::write(self.base().join("mode"), "web").unwrap();
        }
        self.saved_server();
        path
    }

    /// The window name of a native Chromium: from the connect page's path as the browser is given it.
    #[cfg(unix)]
    pub fn window_id(&self) -> String {
        format!(
            "chrome-_{}-Default",
            url_path(&self.base().join("connect.html")).replace(['/', '~'], "_")
        )
    }

    pub fn command(&self, program: &Path) -> Command {
        let mut c = Command::new(program);
        #[cfg(unix)]
        c.env_clear()
            .env("HOME", self.home())
            .env("PATH", self.root.join("bin"))
            .env("CLAD_SNAP_BIN", self.root.join("snap"))
            // the launcher stays as long as its window: here that browser ends at once
            .env("CLAD_DESKTOP_TEST_GRACE_MS", "300")
            .env("TMPDIR", std::env::temp_dir());
        #[cfg(windows)]
        c.env("CLAD_DESKTOP_TEST_HOME", self.home())
            .env("CLAD_DESKTOP_TEST_GRACE_MS", "300")
            .env("CLAD_DESKTOP_TEST_BROWSER", r"C:\Windows\System32\whoami.exe");
        c.stdin(Stdio::null());
        c
    }

    /// Installs version `version` for this user.
    pub fn install(&self, version: &str) {
        #[cfg(unix)]
        self.add_browser("chromium");
        let download = self.root.join(if cfg!(windows) { "download.exe" } else { "download" });
        write_program(&download, &program(version));
        let out = run(self.command(&download).arg("--install"));
        assert!(out.status.success(), "{}", text(&out));
        assert_eq!(self.version(), version);
    }

    pub fn version(&self) -> String {
        let out = run(self.command(&self.installed()).arg("--version"));
        String::from_utf8_lossy(&out.stdout)
            .trim()
            .trim_start_matches("clad-desktop ")
            .to_string()
    }
}

impl Drop for User {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.root);
    }
}

pub fn write_program(path: &Path, bytes: &[u8]) {
    // through a child process, so that no other test thread's fork holds the file open for writing (ETXTBSY)
    #[cfg(unix)]
    {
        let mut child = Command::new("/bin/sh")
            .args(["-c", "cat > \"$0\" && chmod 755 \"$0\""])
            .arg(path)
            .stdin(Stdio::piped())
            .spawn()
            .unwrap();
        child.stdin.take().unwrap().write_all(bytes).unwrap();
        assert!(child.wait().unwrap().success());
    }
    #[cfg(windows)]
    std::fs::write(path, bytes).unwrap();
}

/// Runs, retrying while another test's fork keeps a fresh program busy.
pub fn run(command: &mut Command) -> Output {
    for _ in 0..50 {
        match command.output() {
            Err(e) if e.kind() == std::io::ErrorKind::ExecutableFileBusy => {
                std::thread::sleep(Duration::from_millis(100))
            }
            out => return out.unwrap(),
        }
    }
    panic!("the program stays busy");
}

pub fn text(out: &Output) -> String {
    format!(
        "{}{}",
        String::from_utf8_lossy(&out.stdout),
        String::from_utf8_lossy(&out.stderr)
    )
}

pub fn wait_for(what: impl Fn() -> bool) -> bool {
    let start = Instant::now();
    while !what() {
        if start.elapsed() > Duration::from_secs(10) {
            return false;
        }
        std::thread::sleep(Duration::from_millis(20));
    }
    true
}

#[derive(Default)]
pub struct Served {
    pub files: HashMap<String, Vec<u8>>,
    /// send only this much of files whose path ends so, but announce the full length
    pub cut: Option<(String, usize)>,
    pub delay: Duration,
    pub requests: Vec<String>,
}

pub struct Server {
    pub url: String,
    pub served: Arc<Mutex<Served>>,
}

impl Server {
    pub fn start() -> Server {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}", listener.local_addr().unwrap());
        let served: Arc<Mutex<Served>> = Default::default();
        let shared = served.clone();
        std::thread::spawn(move || {
            for stream in listener.incoming().flatten() {
                let shared = shared.clone();
                std::thread::spawn(move || {
                    let mut stream = stream;
                    let mut reader = BufReader::new(stream.try_clone().unwrap());
                    let mut line = String::new();
                    reader.read_line(&mut line).unwrap_or(0);
                    let path = line.split(' ').nth(1).unwrap_or("").to_string();
                    let mut header = String::new();
                    while reader.read_line(&mut header).unwrap_or(0) > 2 {
                        header.clear();
                    }
                    let (body, cut, delay) = {
                        let mut s = shared.lock().unwrap();
                        s.requests.push(path.clone());
                        let cut = s
                            .cut
                            .clone()
                            .filter(|(end, _)| path.ends_with(end.as_str()))
                            .map(|c| c.1);
                        (s.files.get(&path).cloned(), cut, s.delay)
                    };
                    std::thread::sleep(delay);
                    let (status, body) = body.map_or(("404 Not Found", Vec::new()), |b| ("200 OK", b));
                    let head = format!(
                        "HTTP/1.1 {status}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                        body.len()
                    );
                    let _ = stream.write_all(head.as_bytes());
                    let _ = stream.write_all(&body[..cut.unwrap_or(body.len()).min(body.len())]);
                });
            }
        });
        Server { url, served }
    }

    /// Publishes `program` as the latest release, described and signed as sign.sh does it.
    pub fn publish(&self, key: &Ed25519KeyPair, version: &str, program: &[u8]) {
        let hash = ring::digest::digest(&ring::digest::SHA256, program);
        let manifest = format!(
            "clad-desktop manifest 1\nversion {version}\nfile {ASSET} {} {}\n",
            program.len(),
            hex(hash.as_ref())
        );
        let mut s = self.served.lock().unwrap();
        s.files.insert(
            "/me/clad/releases/latest/download/clad-desktop.manifest.sig".into(),
            key.sign(manifest.as_bytes()).as_ref().to_vec(),
        );
        s.files.insert(
            "/me/clad/releases/latest/download/clad-desktop.manifest".into(),
            manifest.into_bytes(),
        );
        s.files.insert(
            format!("/me/clad/releases/download/v{version}/{ASSET}"),
            program.to_vec(),
        );
    }

    pub fn requests(&self) -> usize {
        self.served.lock().unwrap().requests.len()
    }

    /// `--check-update` or a start of the installed program, pointed at this server.
    pub fn command(&self, user: &User, key: &Ed25519KeyPair) -> Command {
        let mut c = user.command(&user.installed());
        c.env("CLAD_DESKTOP_TEST_URL", &self.url)
            .env("CLAD_DESKTOP_TEST_REPO", "me/clad")
            .env("CLAD_DESKTOP_TEST_PUBKEY", hex(key.public_key().as_ref()));
        c
    }
}
