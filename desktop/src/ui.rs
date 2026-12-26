//! Messages for the user: the console if there is one, else a message box (Windows) or a notification (Linux).

#[cfg(windows)]
static CONSOLE: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

/// The program has no console window of its own on Windows: use the one it was started from, if any.
pub fn attach_console() {
    #[cfg(windows)]
    {
        use windows::Win32::System::Console::{ATTACH_PARENT_PROCESS, AttachConsole};
        // SAFETY: no arguments to get wrong
        let attached = unsafe { AttachConsole(ATTACH_PARENT_PROCESS) }.is_ok();
        CONSOLE.store(attached, std::sync::atomic::Ordering::Relaxed);
    }
}

pub fn info(message: &str) {
    show(message, false);
}

pub fn error(message: &str) {
    show(message, true);
}

fn show(message: &str, error: bool) {
    use std::io::Write;
    // (ignore a closed pipe or a missing console)
    let _ = if error {
        writeln!(std::io::stderr(), "{message}")
    } else {
        writeln!(std::io::stdout(), "{message}")
    };
    #[cfg(windows)]
    if !CONSOLE.load(std::sync::atomic::Ordering::Relaxed) && crate::paths::test_env("CLAD_DESKTOP_TEST_HOME").is_none()
    {
        use windows::Win32::UI::WindowsAndMessaging::{MB_ICONERROR, MB_ICONINFORMATION, MB_OK, MessageBoxW};
        use windows::core::{HSTRING, w};
        let icon = if error { MB_ICONERROR } else { MB_ICONINFORMATION };
        // SAFETY: both strings live until the call returns
        unsafe { MessageBoxW(None, &HSTRING::from(message), w!("Clad"), MB_OK | icon) };
    }
    // started from the applications menu there is no terminal to read
    #[cfg(unix)]
    if error && !std::io::IsTerminal::is_terminal(&std::io::stderr()) {
        notify(message);
    }
}

/// A desktop notification (not in tests).
#[cfg(unix)]
pub fn notify(message: &str) {
    if crate::paths::test_env("CLAD_SNAP_BIN").is_none() {
        let _ = std::process::Command::new("notify-send")
            .args(["Clad", message])
            .status();
    }
}
