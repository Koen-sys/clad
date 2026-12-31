//! Local mode (Linux x86_64): a Clad server of this computer's own. The launcher (app.rs) starts it when the window goes to
//! This PC, and stops it when the window leaves or is closed.
pub mod runtime;
pub mod server;

use std::fs;
use std::io::{BufRead, IsTerminal, Write};
use std::path::Path;
use std::sync::atomic::Ordering;

use crate::{chooser, paths};

extern "C" fn on_signal(_: libc::c_int) {
    chooser::STOP.store(true, Ordering::Relaxed);
}

pub fn catch_signals() {
    // SAFETY: the handler only stores to an atomic
    unsafe {
        let handler = on_signal as extern "C" fn(libc::c_int) as libc::sighandler_t;
        libc::signal(libc::SIGTERM, handler);
        libc::signal(libc::SIGINT, handler);
        // closing the terminal it was started from must not take the server away under the window
        libc::signal(libc::SIGHUP, libc::SIG_IGN);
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
pub fn uninstall(base: &Path) -> Result<String, String> {
    let terminal = std::io::stdin().is_terminal() || paths::test_env("CLAD_DESKTOP_TEST_TTY").is_some();
    let (runtime, data) = (base.join(runtime::DIR), paths::share()?.join("clad"));
    let drop_runtime = runtime.is_dir() && (!terminal || confirm("Remove the downloaded local Clad too?", true));
    let drop_data = data.is_dir() && terminal && confirm("Delete your local projects too?", false);
    let failed = |path: &Path, e: std::io::Error| format!("Cannot remove {}: {e}", path.display());
    if drop_runtime {
        fs::remove_dir_all(&runtime).map_err(|e| failed(&runtime, e))?;
    }
    if drop_data {
        fs::remove_dir_all(&data).map_err(|e| failed(&data, e))?;
    }
    for name in [server::LOG, server::READY] {
        let _ = fs::remove_file(base.join(name));
    }
    Ok(if data.is_dir() {
        format!(" Local projects are kept in {}.", data.display())
    } else {
        String::new()
    })
}
