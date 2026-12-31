//! Updates from the GitHub releases of the repository fixed at build time. A release holds the programs and a manifest
//! signed with ed25519; only what the signed manifest describes is installed, for the next start.
use std::fs::{self, File};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use ring::{digest, signature};
use semver::Version;

use crate::{paths, version};

const REPO: Option<&str> = option_env!("CLAD_DESKTOP_REPO");
/// the ed25519 public key, 64 hex digits
const PUBKEY: Option<&str> = option_env!("CLAD_DESKTOP_PUBKEY");

pub const ASSET: &str = if cfg!(windows) {
    "clad-desktop-windows-x86_64.exe"
} else {
    "clad-desktop-linux-x86_64"
};
const MANIFEST: &str = "clad-desktop.manifest";
const HEADER: &str = "clad-desktop manifest 1";
/// The version of a newer release, as the last check saw it: the Settings page's Update button.
pub const NOTE: &str = "update-available";
const MAX_PROGRAM: u64 = 64 << 20;
#[cfg(target_os = "linux")]
const MAX_BUNDLE: u64 = 2 << 30;
const OFF: &str = "Updating is off: this build has no update repository and key.";

pub struct Source {
    /// https://github.com/owner/name/releases
    pub releases: String,
    pub key: Vec<u8>,
}

fn setting(test_name: &str, built_in: Option<&str>) -> Option<String> {
    let test = paths::test_env(test_name).and_then(|v| v.into_string().ok());
    test.or_else(|| built_in.map(String::from)).filter(|s| !s.is_empty())
}

pub fn source() -> Option<Source> {
    let repo = setting("CLAD_DESKTOP_TEST_REPO", REPO)?;
    let key = unhex(&setting("CLAD_DESKTOP_TEST_PUBKEY", PUBKEY)?).filter(|k| k.len() == 32)?;
    let name = |s: &str| {
        !s.is_empty() && !s.starts_with('.') && s.bytes().all(|b| b.is_ascii_alphanumeric() || b"-_.".contains(&b))
    };
    let (owner, repository) = repo.split_once('/')?;
    if !name(owner) || !name(repository) {
        return None;
    }
    let server = setting("CLAD_DESKTOP_TEST_URL", None).unwrap_or_else(|| "https://github.com".into());
    Some(Source {
        releases: format!("{server}/{repo}/releases"),
        key,
    })
}

fn unhex(s: &str) -> Option<Vec<u8>> {
    let digits = s
        .trim()
        .bytes()
        .map(|b| (b as char).to_digit(16))
        .collect::<Option<Vec<_>>>()?;
    (digits.len() % 2 == 0).then(|| digits.chunks(2).map(|d| (d[0] * 16 + d[1]) as u8).collect())
}

#[derive(Debug, PartialEq)]
pub struct Release {
    pub version: Version,
    pub size: u64,
    sha256: Vec<u8>,
}

/// The manifest's entry for this platform. Its signature has been checked before.
fn parse(manifest: &[u8]) -> Result<Release, String> {
    entry(
        manifest,
        ASSET,
        MAX_PROGRAM,
        "the release has no program for this computer",
    )
}

/// The manifest's entry for the file `wanted`; other files are passed over (newer releases list more of them).
fn entry(manifest: &[u8], wanted: &str, max: u64, missing: &str) -> Result<Release, String> {
    let bad = || "the release manifest is not valid".to_string();
    let text = std::str::from_utf8(manifest).map_err(|_| bad())?;
    let mut lines = text.lines();
    if lines.next() != Some(HEADER) {
        return Err(bad());
    }
    let version = lines
        .next()
        .and_then(|l| l.strip_prefix("version "))
        .and_then(|v| Version::parse(v).ok())
        .ok_or_else(bad)?;
    for line in lines {
        if let ["file", name, size, hash] = line.split(' ').collect::<Vec<_>>()[..]
            && name == wanted
        {
            let size = size.parse().ok().filter(|&n| n > 0 && n <= max).ok_or_else(bad)?;
            let sha256 = unhex(hash).filter(|h| h.len() == 32).ok_or_else(bad)?;
            return Ok(Release { version, size, sha256 });
        }
    }
    Err(missing.into())
}

fn agent() -> ureq::Agent {
    agent_with(Duration::from_secs(300))
}

fn agent_with(timeout: Duration) -> ureq::Agent {
    ureq::Agent::config_builder()
        .https_only(!cfg!(feature = "test-server"))
        .timeout_connect(Some(Duration::from_secs(10)))
        .timeout_global(Some(timeout))
        .user_agent("clad-desktop")
        .build()
        .into()
}

fn get(agent: &ureq::Agent, url: &str) -> Result<impl Read, String> {
    let response = agent
        .get(url)
        .call()
        .map_err(|e| format!("could not download {url}: {e}"))?;
    Ok(response.into_body().into_reader())
}

fn get_small(agent: &ureq::Agent, url: &str, max: u64) -> Result<Vec<u8>, String> {
    let mut data = Vec::new();
    get(agent, url)?
        .take(max + 1)
        .read_to_end(&mut data)
        .map_err(|e| format!("could not download {url}: {e}"))?;
    if data.len() as u64 > max {
        return Err(format!("{url} is too large"));
    }
    Ok(data)
}

/// Downloads into `file` and checks size and hash. `progress` hears how much is there; false stops the download.
fn download(
    agent: &ureq::Agent,
    url: &str,
    release: &Release,
    file: &Path,
    progress: &mut dyn FnMut(u64) -> bool,
) -> Result<(), String> {
    let io = |e: std::io::Error| format!("could not save the download: {e}");
    let mut body = get(agent, url)?.take(release.size + 1);
    let mut out = File::options().write(true).create_new(true).open(file).map_err(io)?;
    let mut hash = digest::Context::new(&digest::SHA256);
    let (mut total, mut buf) = (0u64, vec![0u8; 64 * 1024]);
    loop {
        let n = body
            .read(&mut buf)
            .map_err(|e| format!("the download broke off: {e}"))?;
        if n == 0 {
            break;
        }
        total += n as u64;
        hash.update(&buf[..n]);
        out.write_all(&buf[..n]).map_err(io)?;
        if !progress(total) {
            return Err("the download was stopped".into());
        }
    }
    if total != release.size {
        return Err("the download does not have the size in the manifest".into());
    }
    if hash.finish().as_ref() != release.sha256 {
        return Err("the download does not have the hash in the manifest".into());
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        out.set_permissions(fs::Permissions::from_mode(0o755)).map_err(io)?;
    }
    out.sync_all().map_err(io)
}

/// Puts `new` in place of `current`, keeping the previous program as `old`, and restores that one if `runs` says no.
fn swap(new: &Path, current: &Path, old: &Path, runs: impl Fn(&Path) -> bool) -> Result<(), String> {
    let io = |e: std::io::Error| format!("could not put the update in place: {e}");
    if old.exists() && fs::remove_file(old).is_err() {
        // Windows: still running; move it out of the way
        let nanos = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_nanos());
        fs::rename(old, old.with_extension(format!("old-{nanos}"))).map_err(io)?;
    }
    // Unix: a second name, then one atomic rename over the current one. Windows cannot overwrite a running .exe.
    #[cfg(unix)]
    fs::hard_link(current, old)
        .or_else(|_| fs::copy(current, old).map(drop))
        .map_err(io)?;
    #[cfg(windows)]
    fs::rename(current, old).map_err(io)?;
    if let Err(e) = fs::rename(new, current) {
        if cfg!(windows) {
            let _ = fs::rename(old, current);
        }
        return Err(io(e));
    }
    if !runs(current) {
        #[cfg(windows)]
        let _ = fs::remove_file(current);
        fs::rename(old, current).map_err(io)?;
        return Err("the new version does not run; the previous one was restored".into());
    }
    Ok(())
}

/// The manifest under `url` (a folder of a release), once its signature is checked.
fn signed_manifest(source: &Source, agent: &ureq::Agent, url: &str) -> Result<Vec<u8>, String> {
    let manifest = get_small(agent, &format!("{url}/{MANIFEST}"), 16 * 1024)?;
    let signed = get_small(agent, &format!("{url}/{MANIFEST}.sig"), 64)?;
    signature::UnparsedPublicKey::new(&signature::ED25519, &source.key)
        .verify(&manifest, &signed)
        .map_err(|_| "the release is not signed with the right key: refused")?;
    Ok(manifest)
}

/// The file `name` of the release `version`, downloaded into `file`: only if the release's signed manifest lists it and
/// size and hash are right. `progress` hears (bytes there, bytes wanted); false stops.
#[cfg(target_os = "linux")]
pub fn fetch(
    source: &Source,
    version: &Version,
    name: &str,
    file: &Path,
    progress: &mut dyn FnMut(u64, u64) -> bool,
) -> Result<(), String> {
    let folder = format!("{}/download/v{version}", source.releases);
    let manifest = signed_manifest(source, &agent(), &folder)?;
    let release = entry(&manifest, name, MAX_BUNDLE, "the release has no local version")?;
    if release.version != *version {
        return Err("the release's manifest is for another version".into());
    }
    let size = release.size;
    // hundreds of megabytes: a slow line needs more than the few minutes a program update may take
    let slow = agent_with(Duration::from_secs(4 * 3600));
    download(&slow, &format!("{folder}/{name}"), &release, file, &mut |done| {
        progress(done, size)
    })
}

/// The newest release, from its manifest once the signature is checked, and the installed version if that one is older.
/// Reads nothing else from the release and changes nothing.
fn latest(source: &Source, agent: &ureq::Agent, exe: &Path) -> Result<(Release, Version, bool), String> {
    let manifest = signed_manifest(source, agent, &format!("{}/latest/download", source.releases))?;
    let release = parse(&manifest)?;
    let current = version::of(exe).ok_or("the installed program does not say its version")?;
    let newer = release.version.pre.is_empty() && release.version > current;
    Ok((release, current, newer))
}

enum Done {
    Updated(Version),
    UpToDate(Version),
    Busy,
}

fn update(source: &Source, base: &Path, exe: &Path) -> Result<Done, String> {
    let lock = File::options()
        .create(true)
        .truncate(false)
        .write(true)
        .open(base.join("update.lock"));
    let lock = lock.map_err(|e| format!("could not lock: {e}"))?;
    if lock.try_lock().is_err() {
        return Ok(Done::Busy);
    }
    let agent = agent();
    let (release, current, newer) = latest(source, &agent, exe)?;
    if !newer {
        return Ok(Done::UpToDate(current));
    }

    let new: PathBuf = exe.with_extension("new");
    let _ = fs::remove_file(&new); // left over from an interrupted update; we hold the lock
    let runs = |p: &Path| version::of(p).as_ref() == Some(&release.version);
    let url = format!("{}/download/v{}/{ASSET}", source.releases, release.version);
    let result = download(&agent, &url, &release, &new, &mut |_| true)
        .and_then(|()| {
            if runs(&new) {
                Ok(())
            } else {
                Err("the new version does not run: kept the old one".into())
            }
        })
        .and_then(|()| swap(&new, exe, &exe.with_extension("old"), runs));
    let _ = fs::remove_file(&new);
    result.map(|()| Done::Updated(release.version))
}

pub fn check_now() -> Result<String, String> {
    let Some(source) = source() else { return Ok(OFF.into()) };
    let exe = paths::installed_exe()?;
    if !exe.exists() {
        return Err("Clad desktop is not installed: run it with --install first.".into());
    }
    match update(&source, &paths::base()?, &exe).map_err(|e| format!("Update check: {e}."))? {
        Done::Updated(v) => Ok(format!("Updated to Clad desktop {v}: used from the next start.")),
        Done::UpToDate(v) => Ok(format!("Clad desktop {v} is up to date.")),
        Done::Busy => Ok("Another update check is running.".into()),
    }
}

/// A newer release to ask the user about.
pub struct Offer {
    pub new: Version,
    pub old: Version,
}

/// Looks only: None if there is nothing newer, updating is off, or anything at all goes wrong. Notes what it saw for
/// known(); after an error the earlier note stays.
pub fn available() -> Option<Offer> {
    let (source, exe) = (source()?, paths::installed_exe().ok()?);
    let (release, old, newer) = latest(&source, &agent(), &exe).ok()?;
    let note = paths::base().ok()?.join(NOTE);
    if !newer {
        let _ = fs::remove_file(note);
        return None;
    }
    let _ = fs::write(note, release.version.to_string());
    Some(Offer {
        new: release.version,
        old,
    })
}

/// The newer release the last check saw, if this program is older than it. Reads only the note.
pub fn known() -> Option<Version> {
    source()?;
    let noted = fs::read_to_string(paths::base().ok()?.join(NOTE)).ok()?;
    let noted = Version::parse(noted.trim()).ok()?;
    (noted > Version::parse(&version::own()).ok()?).then_some(noted)
}

/// The user said Update. Returns the version that is installed now.
pub fn install() -> Result<Version, String> {
    let source = source().ok_or(OFF)?;
    match update(&source, &paths::base()?, &paths::installed_exe()?)? {
        Done::Updated(v) | Done::UpToDate(v) => Ok(v),
        Done::Busy => Err("another update is running".into()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn manifest_is_read_strictly() {
        let hash = "ab".repeat(32);
        let good = format!("{HEADER}\nversion 1.2.3\nfile other 1 {hash}\nfile {ASSET} 42 {hash}\n");
        assert_eq!(
            parse(good.as_bytes()).unwrap(),
            Release {
                version: Version::new(1, 2, 3),
                size: 42,
                sha256: vec![0xab; 32]
            }
        );
        for bad in [
            good.replace(HEADER, "something else"),
            good.replace("1.2.3", "1.2"),
            good.replace(" 42 ", " 0 "),
            good.replace(" 42 ", &format!(" {} ", MAX_PROGRAM + 1)),
            good.replace(&format!("42 {hash}"), "42 abcd"),
            good.replace(ASSET, "something-else"),
        ] {
            assert!(parse(bad.as_bytes()).is_err(), "{bad}");
        }
    }

    #[test]
    fn swap_keeps_the_previous_one_and_restores_it() {
        let dir = std::env::temp_dir().join(format!("clad swap {}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let (new, current, old) = (dir.join("p.new"), dir.join("p"), dir.join("p.old"));
        fs::write(&current, "one").unwrap();
        fs::write(&new, "two").unwrap();
        swap(&new, &current, &old, |_| true).unwrap();
        assert_eq!(
            (fs::read(&current).unwrap(), fs::read(&old).unwrap()),
            (b"two".to_vec(), b"one".to_vec())
        );
        fs::write(&new, "broken").unwrap();
        assert!(swap(&new, &current, &old, |_| false).is_err());
        assert_eq!(fs::read(&current).unwrap(), b"two");
        fs::remove_dir_all(&dir).unwrap();
    }
}
