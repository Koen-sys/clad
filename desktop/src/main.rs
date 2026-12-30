// SPDX-License-Identifier: AGPL-3.0-or-later
//! Clad desktop: opens a Clad server in an installed Chromium-based browser in app mode, with its own profile.
//! It starts the browser, looks for an update (at most once an hour) and exits: nothing stays running unless there is one to
//! ask about, and then only while that small window is open. In local mode (Linux) it also runs the server, until the last
//! window is closed.
#![cfg_attr(windows, windows_subsystem = "windows")]

#[cfg(all(feature = "test-server", not(debug_assertions)))]
compile_error!("the test-server feature must never be part of a release build");

mod browser;
mod http;
mod install;
#[cfg(target_os = "linux")]
mod local;
mod paths;
mod popup;
mod prefs;
mod ui;
mod update;
mod version;

const USAGE: &str =
    "usage: clad-desktop [--change-address | --switch-server | --install | --uninstall | --check-update | --version]";

/// The one link the app answers to: the "Switch" button of the Settings page. Anything on any web page could try the
/// scheme, so nothing else does anything.
const SWITCH_URL: &str = "clad-desktop://switch-server";
/// The scheme of SWITCH_URL, as it is registered and allowed.
pub const SCHEME: &str = "clad-desktop";

fn main() {
    ui::attach_console();
    let args: Vec<String> = std::env::args_os()
        .skip(1)
        .map(|a| a.to_string_lossy().into_owned())
        .collect();
    let result = match args.iter().map(String::as_str).collect::<Vec<_>>()[..] {
        [] => open(Start::Normal),
        ["--change-address"] => open(Start::ChangeAddress),
        ["--switch-server"] => open(Start::SwitchServer),
        ["--open-url", url] if url == SWITCH_URL => {
            // it may be a child of the window's browser, which is closed for the switch
            #[cfg(unix)]
            // SAFETY: no arguments; it fails harmlessly for a process group's leader
            unsafe {
                libc::setsid();
            }
            open(Start::SwitchServer)
        }
        ["--open-url", ..] => Ok(()),
        ["--install"] => install::install().map(|b| ui::info(&format!("Clad is installed (browser: {}).", b.program))),
        ["--uninstall"] => install::uninstall().map(|m| ui::info(&m)),
        ["--check-update"] => update::check_now().map(|m| ui::info(&m)),
        ["--version"] => {
            println!("clad-desktop {}", version::own());
            Ok(())
        }
        _ => Err(USAGE.to_string()),
    };
    if let Err(message) = result {
        ui::error(&message);
        std::process::exit(1);
    }
}

#[derive(Clone, Copy, PartialEq)]
enum Start {
    Normal,
    ChangeAddress,
    SwitchServer,
}

/// Run from anywhere but its installed place (a download), it installs itself first.
fn open(how: Start) -> Result<(), String> {
    let installed = paths::running_installed();
    let browser = if installed {
        install::browser()?
    } else {
        install::install()?
    };
    // an update only replaces the program: the desktop file may still be an earlier version's
    #[cfg(unix)]
    if installed {
        install::refresh_shortcut(&browser);
    }
    #[cfg(windows)]
    if installed && let Ok(exe) = paths::installed_exe() {
        install::register_scheme(&exe);
    }
    // local mode (a Clad of this computer's own) is for Linux on x86_64 only; elsewhere there is nothing to choose
    #[cfg(target_os = "linux")]
    if local::SUPPORTED {
        if how == Start::ChangeAddress {
            local::remember(local::Mode::Web);
        } else if how == Start::SwitchServer || local::mode() != Some(local::Mode::Web) {
            return local::run(&browser, how == Start::SwitchServer, installed);
        }
    }
    browser.open(how != Start::Normal)?;
    if installed {
        popup::at_start(&browser);
    }
    Ok(())
}
