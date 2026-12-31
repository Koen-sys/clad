// SPDX-License-Identifier: AGPL-3.0-or-later
//! Clad desktop: opens a Clad server in an installed Chromium-based browser in app mode, with its own profile.
//! It starts the browser, looks for an update (at most once an hour) and exits: nothing stays running unless there is one to
//! ask about, and then only while that small window is open. In local mode (Linux) it also runs the server, until the last
//! window is closed.
#![cfg_attr(windows, windows_subsystem = "windows")]

#[cfg(all(feature = "test-server", not(debug_assertions)))]
compile_error!("the test-server feature must never be part of a release build");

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
use servers::{Server, Servers};

const USAGE: &str =
    "usage: clad-desktop [--change-address | --switch-server | --install | --uninstall | --check-update | --version]";

/// The links the app answers to, both from the Settings page: the chooser, and one entry of its list. Anything on any web
/// page could try the scheme, so nothing else does anything.
const SWITCH_URL: &str = "clad-desktop://switch-server";
const OPEN_URL: &str = "clad-desktop://open?server=";
/// The scheme of these, as it is registered and allowed.
pub const SCHEME: &str = "clad-desktop";

enum Link {
    Chooser,
    Local,
    Server(Server),
}

/// None for everything else, also for a server that is not in the saved list.
fn link(url: &str) -> Option<Link> {
    if url == SWITCH_URL {
        return Some(Link::Chooser);
    }
    let server = shell::decode(url.strip_prefix(OPEN_URL)?);
    if server == servers::LOCAL {
        return shell::LOCAL.then_some(Link::Local);
    }
    let list = Servers::load(&paths::base().ok()?)?;
    list.get(&server).cloned().map(Link::Server)
}

/// Goes where a link says.
fn follow(link: Link) -> Result<(), String> {
    let target = match link {
        Link::Chooser => return open(Ask::Switch),
        Link::Local => None,
        Link::Server(server) => Some(server),
    };
    let base = paths::base()?;
    // a local server runs: its own launcher stops it and opens the server
    #[cfg(target_os = "linux")]
    if let Some(server) = &target
        && local::switch_running(&base, Some(&server.url))
    {
        return Ok(());
    }
    // two clicks open one window
    let Some(one) = chooser::hold_switch(&base)? else {
        return Ok(());
    };
    let browser = install::browser()?;
    // the window of another computer's Clad makes way (Windows: it stays)
    #[cfg(target_os = "linux")]
    prefs::end(&browser.dir()?.join(prefs::WEB));
    let Some(server) = target else {
        chooser::remember(Mode::Local);
        drop(one);
        return open(Ask::No);
    };
    chooser::remember_server(&server.url)?;
    browser.open_server(&server)?;
    drop(one);
    if paths::running_installed() {
        popup::at_start(&browser);
    }
    Ok(())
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
    let base = paths::base()?;
    // local mode (a Clad of this computer's own) is for Linux on x86_64 only
    let local = shell::LOCAL && chooser::mode() == Some(Mode::Local);
    let mut ask = ask;
    if ask == Ask::No && !local {
        // the server used last is opened directly; without one, the chooser
        let last = Servers::load(&base).and_then(|s| s.last().cloned());
        match last.filter(|_| !shell::LOCAL || chooser::mode() == Some(Mode::Web)) {
            Some(server) => {
                chooser::remember_server(&server.url)?;
                browser.open_server(&server)?;
                if installed {
                    popup::at_start(&browser);
                }
                return Ok(());
            }
            None => ask = Ask::Start,
        }
    }
    #[cfg(target_os = "linux")]
    if local::SUPPORTED {
        return local::run(&browser, ask, installed);
    }
    if chooser::run(&browser, ask)? && installed {
        popup::at_start(&browser);
    }
    Ok(())
}
