use std::path::Path;
use std::process::{Command, Stdio};
use std::sync::OnceLock;
use std::time::{Duration, Instant};

use semver::Version;

/// The version of this program, as it was started: an update replaces the file while the program runs.
pub fn own() -> String {
    static OWN: OnceLock<String> = OnceLock::new();
    OWN.get_or_init(read_own).clone()
}

/// Test builds can be given another one by appending a line to the file.
fn read_own() -> String {
    if cfg!(feature = "test-server") {
        const MARK: &[u8] = b"\nCLAD-TEST-VERSION:";
        if let Ok(bytes) = std::env::current_exe().and_then(std::fs::read) {
            let tail = &bytes[bytes.len().saturating_sub(64)..];
            if let Some(at) = tail.windows(MARK.len()).position(|w| w == MARK) {
                return String::from_utf8_lossy(&tail[at + MARK.len()..]).trim().to_string();
            }
        }
    }
    env!("CARGO_PKG_VERSION").to_string()
}

/// What `program --version` says, or None if it does not run properly within 10 seconds.
pub fn of(program: &Path) -> Option<Version> {
    let mut child = Command::new(program)
        .arg("--version")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .ok()?;
    let start = Instant::now();
    while child.try_wait().ok()?.is_none() {
        if start.elapsed() > Duration::from_secs(10) {
            let _ = child.kill();
            let _ = child.wait();
            return None;
        }
        std::thread::sleep(Duration::from_millis(20));
    }
    let out = child.wait_with_output().ok()?;
    let text = String::from_utf8(out.stdout).ok()?;
    let version = text.trim().strip_prefix("clad-desktop ")?;
    out.status.success().then(|| Version::parse(version).ok()).flatten()
}
