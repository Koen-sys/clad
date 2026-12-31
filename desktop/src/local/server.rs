//! The server process: `clad-local serve`, ready when it has written its ready file.
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Seek, SeekFrom};
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt};
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use semver::Version;
use serde_json::Value;

use super::runtime::ENTRY;
use crate::{paths, update};

pub const READY: &str = "local-ready.json";
/// what the server printed, since its last start
pub const LOG: &str = "local.log";
const START: Duration = Duration::from_secs(180);
/// it has 10 seconds to stop; a little more before it is ended
const STOP: Duration = Duration::from_secs(12);

pub struct Server {
    child: Child,
    pub login_url: String,
    /// without the one-time login
    pub url: String,
    ready: PathBuf,
    stopped: bool,
}

/// (port, login link) from the ready file, if it is whole and the link is one of this computer.
fn read_ready(file: &Path) -> Option<(u16, String)> {
    let ready: Value = serde_json::from_slice(&fs::read(file).ok()?).ok()?;
    let port = u16::try_from(ready.get("port")?.as_u64()?).ok().filter(|&p| p > 0)?;
    let url = ready.get("login_url")?.as_str()?;
    let ours = url.starts_with(&format!("http://127.0.0.1:{port}/")) && url.bytes().all(|b| b.is_ascii_graphic());
    ours.then(|| (port, url.to_string()))
}

/// The address of the server another launcher of this user is running.
pub fn running(base: &Path) -> Option<String> {
    let (port, _) = read_ready(&base.join(READY))?;
    Some(format!("http://127.0.0.1:{port}/"))
}

fn last_line(log: &Path) -> Option<String> {
    let mut file = File::open(log).ok()?;
    let length = file.metadata().ok()?.len();
    file.seek(SeekFrom::Start(length.saturating_sub(4096))).ok()?;
    let mut tail = Vec::new();
    file.read_to_end(&mut tail).ok()?;
    let text = String::from_utf8_lossy(&tail);
    let line = text.lines().map(str::trim).rfind(|l| !l.is_empty())?;
    Some(line.chars().take(300).collect())
}

/// What the page says when the server ends before it is ready. Exit codes: see clad-local.
fn failure(code: Option<i32>, said: Option<String>) -> String {
    let short = match code {
        Some(3) => return "Clad is already running on this computer.".into(),
        Some(4) => return "Clad cannot use its data folder.".into(),
        Some(5) => return "Clad cannot use a network port.".into(),
        Some(6) => "Clad could not start",
        _ => "Clad did not start",
    };
    let why = said.unwrap_or_else(|| "the server ended".into());
    format!("{short}: {}", why.strip_prefix("clad-local: ").unwrap_or(&why))
}

impl Server {
    /// Starts the server in `runtime` with its data in `data` and waits until it answers. `cancel` true: stop it again.
    pub fn start(
        base: &Path,
        runtime: &Path,
        version: &Version,
        data: &Path,
        cancel: &mut dyn FnMut() -> bool,
    ) -> Result<Server, String> {
        let io = |e: std::io::Error| format!("Clad did not start: {e}");
        fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(data)
            .map_err(io)?;
        let (ready, log) = (base.join(READY), base.join(LOG));
        let _ = fs::remove_file(&ready);
        let _ = fs::remove_file(&log);
        let out = OpenOptions::new()
            .append(true)
            .create(true)
            .mode(0o600)
            .open(&log)
            .map_err(io)?;
        let mut command = Command::new(runtime.join(ENTRY));
        command
            .arg("serve")
            .arg("--data")
            .arg(data)
            .args(["--port", "0", "--ready-file"])
            .arg(&ready)
            .current_dir(data)
            // the bundled Python must not pick up the user's
            .env_remove("PYTHONHOME")
            .env_remove("PYTHONPATH")
            .stdin(Stdio::null())
            .stdout(out.try_clone().map_err(io)?)
            .stderr(out)
            .process_group(0);
        // optional packs come from the same release, signed with the same key
        if let Some(source) = update::source() {
            let key: String = source.key.iter().map(|b| format!("{b:02x}")).collect();
            command
                .env("CLAD_PACK_URL", format!("{}/download/v{version}", source.releases))
                .env("CLAD_PACK_PUBKEY", key);
        }
        // should the launcher be killed, the server goes too (the thread that starts it lives as long as the launcher)
        // SAFETY: prctl only, between fork and exec
        unsafe {
            command.pre_exec(|| {
                libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGTERM);
                Ok(())
            });
        }
        let mut server = Server {
            child: command.spawn().map_err(io)?,
            login_url: String::new(),
            url: String::new(),
            ready: ready.clone(),
            stopped: false,
        };
        let started = Instant::now();
        loop {
            if let Some((port, url)) = read_ready(&ready) {
                server.url = format!("http://127.0.0.1:{port}/");
                server.login_url = url;
                return Ok(server);
            }
            if let Ok(Some(status)) = server.child.try_wait() {
                return Err(failure(status.code(), last_line(&log)));
            }
            if cancel() || started.elapsed() > START {
                return Err("Clad did not start in time.".into());
            }
            std::thread::sleep(Duration::from_millis(100));
        }
    }

    pub fn alive(&mut self) -> bool {
        matches!(self.child.try_wait(), Ok(None))
    }

    fn signal(&self, signal: libc::c_int, group: bool) {
        let pid = self.child.id() as libc::pid_t;
        // SAFETY: our own child, or its process group
        unsafe { libc::kill(if group { -pid } else { pid }, signal) };
    }

    /// SIGTERM, wait, then kill; and whatever it left running goes too.
    pub fn stop(&mut self) {
        // once: afterwards the process id may be someone else's
        if std::mem::replace(&mut self.stopped, true) {
            return;
        }
        let wait = paths::test_env("CLAD_DESKTOP_TEST_STOP_MS")
            .and_then(|v| v.to_str()?.parse().ok())
            .map_or(STOP, Duration::from_millis);
        if self.alive() {
            self.signal(libc::SIGTERM, false);
            let start = Instant::now();
            while self.alive() && start.elapsed() < wait {
                std::thread::sleep(Duration::from_millis(50));
            }
        }
        self.signal(libc::SIGKILL, true);
        let _ = self.child.wait();
        let _ = fs::remove_file(&self.ready);
    }
}

impl Drop for Server {
    fn drop(&mut self) {
        self.stop();
    }
}
