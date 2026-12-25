# Clad desktop (Linux and Windows)

A Clad window of its own that connects to the computer running Clad. Everything is computed there; this computer only
shows it, with your graphics card. One small program that opens an installed Chromium-based browser in app mode with its
own profile, then exits. Nothing stays running.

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

## Use

Start **Clad** and type the address of the computer that runs it, for example `192.168.1.20`. A port
(`192.168.1.20:8801`), a host name or a full `http://` / `https://` address work too. Without a port it tries
http 8801, https 443, https 8801 and http 80. Then log in as in the browser. Next time it goes straight there.

On Linux the window has your desktop's own title bar (the browser's "GTK" appearance). It is set once; if you pick
another theme in the app's browser settings, yours stays.

**Change the address**: Linux: right-click the Clad icon > Change address. Windows: Start menu > "Clad - change address".

Only connect to addresses you trust. Over plain `http` your password and your models are not encrypted: use it on your
own network or through a VPN, or put Clad behind https.

## Updates

After the window is started the app asks GitHub, at most once a day, for a newer release. An update is only installed if
its signed description, size and hash are right and the new program runs; it is used from the next start, and the
previous program is kept next to it (`.old`). Check by hand with `clad-desktop --check-update`.

## "Can't reach Clad"

- Is Clad running on the other computer? Open the same address in a normal browser there and here.
- A firewall may block port 8801.
- An https address needs a certificate that your browser accepts.

## Check that the graphics card is used

The app leaves the browser's graphics settings alone. Open the same browser normally and go to `chrome://gpu`
(Edge: `edge://gpu`): "WebGL" and "Compositing" should say "Hardware accelerated". If not, update the graphics driver and
check the browser setting "Use graphics acceleration when available".

## Remove

This deletes the app and its profile, so the saved address and the login in the app are gone too.

- Windows: Settings > Apps > Installed apps > Clad > Uninstall
- Linux: `~/.local/share/clad-desktop/clad-desktop --uninstall`

## Commands

`clad-desktop [--change-address | --install | --uninstall | --check-update | --version]`; without one it opens Clad.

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
