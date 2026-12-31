// SPDX-License-Identifier: AGPL-3.0-or-later
//! Clad desktop: opens a Clad server in an installed Chromium-based browser in app mode, with its own profile.
//! It starts the browser, looks for an update (at most once an hour) and exits: nothing stays running unless there is one to
//! ask about, and then only while that small window is open. In local mode (Linux) it also runs the server, until the last
//! window is closed.
#![cfg_attr(windows, windows_subsystem = "windows")]

#[cfg(all(feature = "test-server", not(debug_assertions)))]
compile_error!("the test-server feature must never be part of a release build");

mod app;
mod browser;
mod chooser;
mod http;
mod install;
#[cfg(target_os = "linux")]
mod local;
mod paths;
mod popup;
mod prefs;
mod servers;
mod shell;
mod ui;
mod update;
mod version;

use chooser::{Ask, Mode};
use servers::Servers;

const USAGE: &str =
    "usage: clad-desktop [--change-address | --switch-server | --install | --uninstall | --check-update | --version]";

/// The links the app answers to, from Clad's pages that cannot send their window to the launcher's page (an earlier server
/// version) and the connect page: the chooser, and one entry of the list. Anything on any web page could try the scheme, so
/// nothing else does anything.
const SWITCH_URL: &str = "clad-desktop://switch-server";
const OPEN_URL: &str = "clad-desktop://open?server=";
/// Settings' source link: this one address, in the computer's own browser (a link in the app's window would replace Clad).
const SOURCE_LINK: &str = "clad-desktop://source";
const SOURCE: &str = "https://github.com/Koen-sys/clad";
/// The scheme of these, as it is registered and allowed.
pub const SCHEME: &str = "clad-desktop";

enum Link {
    Chooser,
    /// servers::LOCAL, or a saved server's origin
    Open(String),
    Source,
}

/// None for everything else, also for a server that is not in the saved list.
fn link(url: &str) -> Option<Link> {
    if url == SWITCH_URL {
        return Some(Link::Chooser);
    }
    if url == SOURCE_LINK {
        return Some(Link::Source);
    }
    let server = shell::decode(url.strip_prefix(OPEN_URL)?);
    if server == servers::LOCAL {
        return shell::LOCAL.then_some(Link::Open(server));
    }
    let list = Servers::load(&paths::base().ok()?)?;
    list.get(&server).map(|_| Link::Open(server))
}

/// Goes where a link says.
fn follow(link: Link) -> Result<(), String> {
    let target = match link {
        Link::Open(target) => target,
        Link::Chooser => return open(Ask::Switch),
        Link::Source => return browse(SOURCE),
    };
    let base = paths::base()?;
    // a launcher runs: it does it
    if app::switch_running(&base, Some(&target)) {
        return Ok(());
    }
    // a window without a launcher makes way (Windows: it stays)
    #[cfg(target_os = "linux")]
    prefs::end(&install::browser()?.dir()?.join(prefs::WEB));
    if target == servers::LOCAL {
        chooser::remember(Mode::Local);
    } else {
        chooser::remember_server(&target)?;
    }
    open(Ask::No)
}

/// Opens `url` in the computer's default browser.
fn browse(url: &str) -> Result<(), String> {
    let opener = if cfg!(windows) { "explorer" } else { "xdg-open" };
    let child = std::process::Command::new(opener).arg(url).spawn();
    child.map(drop).map_err(|e| format!("Cannot run {opener}: {e}"))
}

fn main() {
    ui::attach_console();
    let args: Vec<String> = std::env::args_os()
        .skip(1)
        .map(|a| a.to_string_lossy().into_owned())
        .collect();
    let result = match args.iter().map(String::as_str).collect::<Vec<_>>()[..] {
        [] => open(Ask::No),
        ["--change-address" | "--switch-server"] => open(Ask::Switch),
        ["--open-url", url] => match link(url) {
            Some(link) => {
                // it may be a child of the window's browser, which is closed for the switch
                #[cfg(unix)]
                // SAFETY: no arguments; it fails harmlessly for a process group's leader
                unsafe {
                    libc::setsid();
                }
                follow(link)
            }
            None => Ok(()),
        },
        ["--open-url", ..] => Ok(()),
        ["--install"] => install::install().map(|b| ui::info(&format!("Clad is installed (browser: {}).", b.program))),
        ["--uninstall"] => install::uninstall().map(|m| ui::info(&m)),
        // (the launcher's own: it starts the updated program with it, app.rs)
        ["--resume"] => open(Ask::Resume),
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

/// Run from anywhere but its installed place (a download), it installs itself first.
fn open(ask: Ask) -> Result<(), String> {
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
    app::run(&browser, ask, installed)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_exact_source_link_opens_the_source() {
        assert!(matches!(link(SOURCE_LINK), Some(Link::Source)));
        for url in [
            "clad-desktop://source/",
            "clad-desktop://source?url=http://x",
            "https://github.com/Koen-sys/clad",
        ] {
            assert!(link(url).is_none(), "{url}");
        }
    }
}
