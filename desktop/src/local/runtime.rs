//! The downloaded server: <program folder>/runtime/<version>/, from the release of the app's own version, and only what the
//! release's signed manifest describes.
use std::fs::{self, File};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use semver::Version;

use crate::update;

pub const DIR: &str = "runtime";
/// the program in it that starts the server
pub const ENTRY: &str = "bin/clad-local";

/// (what is being done, percent) to the page; false: the user has left, stop.
pub type Report<'a> = &'a mut dyn FnMut(&'static str, Option<u32>) -> bool;

fn complete(dir: &Path) -> bool {
    dir.join(ENTRY).is_file()
}

/// The newest complete one before `own`: it works while the matching one cannot be downloaded (offline after an update).
fn older(runtimes: &Path, own: &Version) -> Option<(PathBuf, Version)> {
    fs::read_dir(runtimes)
        .ok()?
        .flatten()
        .filter_map(|e| Some((e.path(), Version::parse(e.file_name().to_str()?).ok()?)))
        .filter(|(dir, version)| version < own && complete(dir))
        .max_by(|a, b| a.1.cmp(&b.1))
}

/// The server's folder for version `own`, downloading and unpacking it if it is not there.
pub fn ensure(base: &Path, own: &Version, report: Report) -> Result<(PathBuf, Version), String> {
    let runtimes = base.join(DIR);
    let dir = runtimes.join(own.to_string());
    if complete(&dir) {
        return Ok((dir, own.clone()));
    }
    match install(&runtimes, &dir, own, report) {
        Ok(()) => Ok((dir, own.clone())),
        Err(e) => older(&runtimes, own).ok_or(e),
    }
}

fn install(runtimes: &Path, dir: &Path, own: &Version, report: Report) -> Result<(), String> {
    let source = update::source().ok_or("This build cannot download the local version.")?;
    fs::create_dir_all(runtimes).map_err(|e| format!("Cannot create {}: {e}", runtimes.display()))?;
    let part = runtimes.join("download.part");
    let new = runtimes.join(format!("{own}.new"));
    // left over from an interrupted one; the lock is ours
    let _ = fs::remove_file(&part);
    let _ = fs::remove_dir_all(&new);
    let _ = fs::remove_dir_all(dir);

    let name = format!("clad-local-{own}-linux-x86_64.tar.zst");
    let (mut shown, mut told) = (None, Instant::now());
    report("Downloading", Some(0));
    let result = update::fetch(&source, own, &name, &part, &mut |done, size| {
        let percent = Some((done * 100 / size) as u32);
        // the page hears of each percent; a closed window is noticed within half a second
        if percent == shown && told.elapsed() < Duration::from_millis(500) {
            return true;
        }
        (shown, told) = (percent, Instant::now());
        report("Downloading", percent)
    })
    .and_then(|()| unpack(&part, &new, report))
    .and_then(|()| fs::rename(&new, dir).map_err(|e| format!("could not put the download in place: {e}")));
    let _ = fs::remove_file(&part);
    let _ = fs::remove_dir_all(&new);
    result
}

fn unpack(archive: &Path, into: &Path, report: Report) -> Result<(), String> {
    let io = |e: std::io::Error| format!("could not unpack: {e}");
    fs::create_dir(into).map_err(io)?;
    let errors = into.with_extension("err");
    let mut child = Command::new("tar")
        .arg("--zstd")
        .arg("-xf")
        .arg(archive)
        .arg("-C")
        .arg(into)
        .args(["--strip-components=1", "--no-same-owner"])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(File::create(&errors).map_err(io)?)
        .spawn()
        .map_err(|e| format!("could not unpack (tar): {e}"))?;
    let status = loop {
        if let Some(status) = child.try_wait().map_err(io)? {
            break Ok(status);
        }
        if !report("Unpacking", None) {
            let _ = child.kill();
            let _ = child.wait();
            break Err("stopped".to_string());
        }
        std::thread::sleep(Duration::from_millis(100));
    };
    let said = fs::read_to_string(&errors).unwrap_or_default();
    let _ = fs::remove_file(&errors);
    if !status?.success() {
        // the first line says what is wrong, the later ones that tar gave up
        let why = said.lines().next().unwrap_or("tar failed");
        return Err(format!("could not unpack: {why}"));
    }
    if !complete(into) {
        return Err("the download is not a local Clad".into());
    }
    Ok(())
}

/// After the server in `current` has started: the others are not needed any more.
pub fn keep_only(base: &Path, current: &Path) {
    for entry in fs::read_dir(base.join(DIR)).into_iter().flatten().flatten() {
        if entry.path() != current && entry.file_type().is_ok_and(|t| t.is_dir()) {
            let _ = fs::remove_dir_all(entry.path());
        }
    }
}
