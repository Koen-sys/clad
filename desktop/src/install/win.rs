//! Start menu and desktop shortcuts, and the entry under "Installed apps".
use std::path::{Path, PathBuf};

use windows::Win32::System::Com::{
    CLSCTX_INPROC_SERVER, COINIT_APARTMENTTHREADED, CoCreateInstance, CoInitializeEx, CoTaskMemFree, IPersistFile,
    STGM_READ,
};
use windows::Win32::System::Registry::{HKEY_CURRENT_USER, REG_SZ, RegDeleteTreeW, RegSetKeyValueW};
use windows::Win32::UI::Shell::{
    FOLDERID_Desktop, FOLDERID_Programs, IShellLinkW, KF_FLAG_DEFAULT, SHGetKnownFolderPath, ShellLink,
};
use windows::core::{GUID, HSTRING, Interface};

use crate::browser::Browser;
use crate::{paths, version};

const UNINSTALL_KEY: &str = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\CladDesktop";

fn folder(id: &GUID, test_name: &str) -> Result<PathBuf, String> {
    if let Some(root) = paths::test_env("CLAD_DESKTOP_TEST_HOME") {
        return Ok(PathBuf::from(root).join(test_name));
    }
    // SAFETY: the returned string is copied and then freed, as documented
    unsafe {
        let raw = SHGetKnownFolderPath(id, KF_FLAG_DEFAULT, None).map_err(|e| format!("No such folder: {e}"))?;
        let path = raw.to_string();
        CoTaskMemFree(Some(raw.0.cast()));
        path.map(PathBuf::from).map_err(|e| e.to_string())
    }
}

/// (file, arguments)
fn links() -> Result<[(PathBuf, &'static str); 3], String> {
    let menu = folder(&FOLDERID_Programs, "Programs")?;
    let desktop = folder(&FOLDERID_Desktop, "Desktop")?;
    Ok([
        (menu.join("Clad.lnk"), ""),
        (menu.join("Clad - change address.lnk"), "--change-address"),
        (desktop.join("Clad.lnk"), ""),
    ])
}

fn link() -> windows::core::Result<IShellLinkW> {
    // SAFETY: plain COM calls; initialising twice is harmless
    unsafe {
        let _ = CoInitializeEx(None, COINIT_APARTMENTTHREADED);
        CoCreateInstance(&ShellLink, None, CLSCTX_INPROC_SERVER)
    }
}

fn save(file: &Path, exe: &Path, args: &str, icon: &Path) -> windows::core::Result<()> {
    let link = link()?;
    // SAFETY: the HSTRINGs live until the calls return
    unsafe {
        link.SetPath(&HSTRING::from(exe))?;
        link.SetArguments(&HSTRING::from(args))?;
        link.SetIconLocation(&HSTRING::from(icon), 0)?;
        if let Some(dir) = exe.parent() {
            link.SetWorkingDirectory(&HSTRING::from(dir))?;
        }
        link.SetDescription(&HSTRING::from("Connect to a Clad server"))?;
        link.cast::<IPersistFile>()?.Save(&HSTRING::from(file), true)
    }
}

fn target(file: &Path) -> windows::core::Result<PathBuf> {
    let link = link()?;
    let mut buf = [0u16; 1024];
    // SAFETY: the buffer's length goes with it
    unsafe {
        link.cast::<IPersistFile>()?.Load(&HSTRING::from(file), STGM_READ)?;
        link.GetPath(&mut buf, std::ptr::null_mut(), 0)?;
    }
    let len = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
    Ok(PathBuf::from(String::from_utf16_lossy(&buf[..len])))
}

fn set_value(name: &str, value: &str) {
    let data = HSTRING::from(value);
    let bytes = (data.len() as u32 + 1) * 2;
    // SAFETY: the data pointer and size describe the zero terminated string
    let _ = unsafe {
        RegSetKeyValueW(
            HKEY_CURRENT_USER,
            &HSTRING::from(UNINSTALL_KEY),
            &HSTRING::from(name),
            REG_SZ.0,
            Some(data.as_ptr().cast()),
            bytes,
        )
    };
}

pub fn shortcuts(_: &Browser, exe: &Path, icon: &Path) -> Result<(), String> {
    for (file, args) in links()? {
        if let Some(dir) = file.parent() {
            std::fs::create_dir_all(dir).map_err(|e| format!("Cannot create {}: {e}", dir.display()))?;
        }
        save(&file, exe, args, icon).map_err(|e| format!("Cannot make the shortcut {}: {e}", file.display()))?;
    }
    if paths::test_env("CLAD_DESKTOP_TEST_HOME").is_none() {
        set_value("DisplayName", "Clad");
        set_value("DisplayVersion", &version::own());
        set_value("DisplayIcon", &icon.display().to_string());
        set_value("InstallLocation", &exe.parent().unwrap_or(exe).display().to_string());
        set_value("UninstallString", &format!("\"{}\" --uninstall", exe.display()));
    }
    Ok(())
}

pub fn remove_shortcuts(exe: &Path) -> Result<(), String> {
    for (file, _) in links()? {
        // only our own: another "Clad" shortcut points elsewhere. Windows may store the long form of a short (8.3) path,
        // so compare the resolved paths (the program still exists here)
        let real = |p: &Path| p.canonicalize().unwrap_or_else(|_| p.to_path_buf());
        let ours = |t: PathBuf| {
            real(&t)
                .to_string_lossy()
                .eq_ignore_ascii_case(&real(exe).to_string_lossy())
        };
        if file.exists() && target(&file).is_ok_and(ours) {
            let _ = std::fs::remove_file(&file);
        }
    }
    if paths::test_env("CLAD_DESKTOP_TEST_HOME").is_none() {
        // SAFETY: deletes our own key only
        let _ = unsafe { RegDeleteTreeW(HKEY_CURRENT_USER, &HSTRING::from(UNINSTALL_KEY)) };
    }
    Ok(())
}
