use std::path::PathBuf;

pub const EXE: &str = if cfg!(windows) {
    "clad-desktop.exe"
} else {
    "clad-desktop"
};

/// Test builds only.
pub fn test_env(name: &str) -> Option<std::ffi::OsString> {
    if cfg!(feature = "test-server") {
        std::env::var_os(name)
    } else {
        None
    }
}

fn env_dir(name: &str) -> Option<PathBuf> {
    std::env::var_os(name).map(PathBuf::from).filter(|p| p.is_absolute())
}

#[cfg(unix)]
pub fn home() -> Result<PathBuf, String> {
    env_dir("HOME").ok_or_else(|| "HOME is not set.".into())
}

/// ~/.local/share (XDG_DATA_HOME)
#[cfg(unix)]
pub fn share() -> Result<PathBuf, String> {
    match env_dir("XDG_DATA_HOME") {
        Some(dir) => Ok(dir),
        None => Ok(home()?.join(".local/share")),
    }
}

/// The folder of the installed program.
pub fn base() -> Result<PathBuf, String> {
    #[cfg(unix)]
    return Ok(share()?.join("clad-desktop"));
    #[cfg(windows)]
    {
        if let Some(root) = test_env("CLAD_DESKTOP_TEST_HOME") {
            return Ok(PathBuf::from(root).join("Local").join("CladDesktop"));
        }
        env_dir("LOCALAPPDATA")
            .map(|d| d.join("CladDesktop"))
            .ok_or_else(|| "LOCALAPPDATA is not set.".into())
    }
}

pub fn installed_exe() -> Result<PathBuf, String> {
    Ok(base()?.join(EXE))
}

pub fn running_installed() -> bool {
    let canon = |p: std::io::Result<PathBuf>| p.and_then(|p| p.canonicalize()).ok();
    let me = canon(std::env::current_exe());
    me.is_some() && me == canon(installed_exe().map_err(std::io::Error::other))
}
