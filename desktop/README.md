# Clad desktop (Linux and Windows)

A Clad window of its own that connects to the computer running Clad (everything is computed there; this computer only
shows it, with your graphics card), or on Linux runs a Clad of its own. One small program that opens an installed Chromium-based browser in app mode with its
own profile. It stays running (small, idle) as long as that window is open, so that the window can switch servers; closing
the window ends it.

You need Chrome, Chromium, Brave, Edge or Vivaldi (Windows: Edge is already there) and a network path to the computer
that runs Clad (same network, or your own VPN or port forward).

## Install

**Windows 10/11**: download `clad-desktop-windows-x86_64.exe` from the
[latest release](https://github.com/Koen-sys/clad/releases/latest) and double-click it. It installs itself and opens. The
program is not code signed, so SmartScreen may warn: "More info" > "Run anyway".

**Linux**: download `clad-desktop-linux-x86_64` from the same page, then in that folder:

    chmod +x clad-desktop-linux-x86_64 && ./clad-desktop-linux-x86_64

No admin rights are needed. Running a download again updates the installed app (never to an older version) and keeps your
address and login.

## The list of servers

The first start shows one list: **This PC** (Linux x86_64 only) and your saved servers. Click one to open it; the next start
opens it directly. **Add server** takes an address (and a name, if you like; else it is called after its host) and saves it
when Clad answers there. The small buttons next to a server rename and remove it. Up to 20 servers; each keeps its own login.

To switch, open **Settings** in the Clad window and click another entry under "Server": the same window loads it.
**Manage** there shows the list itself, also in that window.
From the app, whatever the server's pages show: Linux: right-click the Clad icon (dash or taskbar) > **Switch server** (or
`clad-desktop --switch-server`); Windows: Start menu > "Clad - change address". The app cannot steer a window from
outside, so on Linux this one replaces the window (on Windows it opens another).

- **Web** connects to a computer that runs Clad, as described below.
- **Local** runs Clad on this computer. The first time, the app downloads it from its own release (a few hundred MB, checked
  like an update; `tar` and `zstd` are needed) and after an app update it downloads the matching one; if it cannot, the
  previous one is used. It listens only on this computer and stops when the last Clad window is closed.
  The program is in `~/.local/share/clad-desktop/runtime/`, your projects in `~/.local/share/clad/`, the last server messages
  in `~/.local/share/clad-desktop/local.log`.

"Open in Bambu Studio" does not ask: the app's own profile allows that one kind of link (`bambustudio:`) for this computer
and for every saved server. Your normal browser is unchanged.

Windows has no Local mode yet: it connects to a server.

The "Server" list is there when the app is 1.1.2 or newer and the Clad server is new enough to show it: the app hands the
page its saved names and addresses in the address's fragment (not sent to the server), so only open servers you trust.
With them goes the address of a page the launcher serves to this computer only (127.0.0.1, a random path). Picking an entry
sends the window there, and the launcher sends it on: it checks that the server answers, or starts Local first. Another
site can send a window there too, but cannot read anything from it, so it never sees Local's one-time login link.
A server added while Clad is open may ask before it opens Bambu Studio, until Clad is started again.

A Clad server with older pages uses links instead, `clad-desktop://switch-server` and
`clad-desktop://open?server=<saved address, or local>` (these replace the window), which the app registers for your user (Linux: the hidden `clad-desktop-url.desktop`; Windows: `HKCU\Software\Classes\clad-desktop`). It
answers to nothing else, and to no address that is not in the list.

## Use (Web)

An address is a host or IP address, for example `192.168.1.20`. A port (`192.168.1.20:8801`), a host name or a full
`http://` / `https://` address work too. Without a port it tries http 8801, https 443, https 8801 and http 80. Then log in
as in the browser.

The window starts maximized; F11 gives real full screen and back.

Print, simulation, generative design and render open in the same window: the project name at the top leads back to where
you were, the home icon to all projects.

Downloads (3MF, STEP, STL, zip) are saved without the browser's "insecure download" question, without a "where to save"
dialog, and several at once: the app's own profile allows that for http. A value you changed in the app's browser settings
stays. Your normal browser is unchanged. The settings are written while the app is closed: if a notification asks you to,
close all Clad windows once and open Clad again.

On Linux the window looks like your desktop's (the browser's "GTK" appearance). On GNOME, with a browser older than
version 160 (not Flatpak, Snap or Vivaldi), the app runs as an X11 window (Xwayland), so that GNOME draws its normal title
bar; from version 160 the browser draws a GNOME header bar itself. This is set once, and again when the browser passes 160:
a theme or title bar setting you pick in the app's browser settings stays.

The browser's own popups do not show in the Clad window: no "Save password?", autofill, translate, "Restore pages?" or
download list, and permission questions are answered with no (copy and paste in Clad work). The source link in Settings
opens in your normal browser.

With a Flatpak browser, a Clad icon you pinned may have to be pinned again after version 1.0.3.

**Change the address**: add the new one in the list and remove the old one (Windows: also Start menu > "Clad - change
address").

Only connect to addresses you trust. Over plain `http` your password and your models are not encrypted: use it on your
own network or through a VPN, or put Clad behind https.

## Updates

When you start the app and there is a newer release, a small window says that a new version is available, with **Update** and
**Later**. Nothing is downloaded or installed unless you press Update. It is used after you close Clad and open it again. After
Later (or closing the window) it asks again at the first start at least a day later.

**Settings** in the Clad window has an **Update to 1.x.y** button while the app knows of a newer release (also after Later).
It installs the same way and starts the new program in the same window, on the same server (if that cannot be done: "Restart
Clad to finish."). The app hands the version to the page with the server list, so a release found just now shows from the
next server switch or start on. It needs a Clad server new enough to show the button. A server's page can send the window to
the button's address by itself; all that can do is install the signed release.

The app looks for a release at most once an hour, after the Clad window is started, and says nothing when you are offline. An
update is only installed if its signed description, size and hash are right and the new program runs; the previous program is
kept next to it (`.old`). `clad-desktop --check-update` in a terminal checks and installs at once, without asking.

The small window is a page that the program serves only to this computer (127.0.0.1, a random address) while it is open.

## "Can't reach Clad"

- Is Clad running on the other computer? Open the same address in a normal browser there and here. **Servers** on that
  screen goes back to the list.
- A firewall may block port 8801.
- An https address needs a certificate that your browser accepts.

## Check that the graphics card is used

The app leaves the browser's graphics settings alone. Open the same browser normally and go to `chrome://gpu`
(Edge: `edge://gpu`): "WebGL" and "Compositing" should say "Hardware accelerated". If not, update the graphics driver and
check the browser setting "Use graphics acceleration when available".

## Remove

This deletes the app and its profile, so the saved address and the login in the app are gone too. The downloaded local Clad
goes as well (in a terminal you are asked), your local projects stay unless you say otherwise.

- Windows: Settings > Apps > Installed apps > Clad > Uninstall
- Linux: `~/.local/share/clad-desktop/clad-desktop --uninstall`

## Commands

`clad-desktop [--change-address | --switch-server | --install | --uninstall | --check-update | --version]`; without one it opens Clad.
(`--open-url <link>` is what the system runs for a `clad-desktop:` link.)

## For developers

    cargo test --features test-server        # fake browser, fake release server, throwaway keys

`CLAD_DESKTOP_REPO=owner/name` and `CLAD_DESKTOP_PUBKEY=<64 hex>` at build time turn updating on. The repository must be
public: no token is built in. The `test-server` feature (other server, key, folders) cannot be built in release.

### Setting up releases (once)

1. The workflows are in `.github/workflows/desktop-*.yml` of the repository. It must be public. The app follows its *latest*
   release, so every release in it that is not a prerelease must be one of the desktop app.
2. Make a key and keep it safe and private; if it is lost or leaked, installed apps have to be replaced by hand:

       openssl genpkey -algorithm ed25519 -out clad-desktop.pem
       openssl pkey -in clad-desktop.pem -pubout -outform DER | tail -c 32 | od -An -v -tx1 | tr -d ' \n'

3. In the repository's settings add the variable `CLAD_DESKTOP_PUBKEY` (the second command's output) and the secret
   `CLAD_DESKTOP_SIGNING_KEY` (the whole `.pem` file).
4. Set `version` in `Cargo.toml` (and `Cargo.lock`), commit, and push a tag `v<version>`.

### What a release holds

- `clad-desktop-linux-x86_64`, `clad-desktop-windows-x86_64.exe`: the app.
- `clad-local-<version>-linux-x86_64.tar.zst` and `clad-pack-{sim,render,print}-…`: Local mode. CI builds them with
  `tools/build_local_bundle.sh`; CalculiX is the conda-forge build pinned in `tools/local/ccx-lock.txt`.
- `clad-desktop.manifest` and `.sig`: sizes and hashes of the files above, signed.
- `clad-sources-<version>-<group>.tar`, in a release of their own (tag `sources-<version>`, prerelease, never latest; the app release notes link to it): the source of the AGPL, GPL and LGPL parts of those archives (Clad itself, core,
  wheels, sim, render, print, ubuntu). Each archive's `SOURCES.txt` says which file holds what. `tools/local/sources.py`
  collects them and pins the versions: after updating gmsh, nanocct, imageio-ffmpeg, Bambu Studio or a wheel with system
  libraries, update it too, or the release stops with a message.

Keep the source files on a release as long as its programs are offered there.
