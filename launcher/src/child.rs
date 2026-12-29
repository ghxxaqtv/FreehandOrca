//! Keep standard streams untouched. In particular do not proxy, buffer or resend Pi prompts.
use anyhow::Result;
#[cfg(windows)]
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
use std::{
    path::Path,
    process::{Child, Command},
};

pub fn command(exe: &Path) -> Command {
    #[allow(unused_mut)]
    let mut cmd = Command::new(exe);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(windows_sys::Win32::System::Threading::CREATE_NO_WINDOW);
    }
    cmd
}
// If Orca forcibly ends this launcher, the associated RPC process should not retain the session lock.
#[cfg(windows)]
pub fn guard(child: &Child) -> Result<OwnedHandle> {
    use std::{
        mem::{size_of_val, zeroed},
        ptr,
    };
    use windows_sys::Win32::System::JobObjects::*;
    // SAFETY: the job handle is exclusively owned; SetInformation copies the stack-allocated limits.
    // The child's process handle is borrowed only for the duration of AssignProcessToJobObject.
    unsafe {
        let raw = CreateJobObjectW(ptr::null(), ptr::null());
        if raw.is_null() {
            return Err(std::io::Error::last_os_error().into());
        }
        let job = OwnedHandle::from_raw_handle(raw);
        let mut limits: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = zeroed();
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        if SetInformationJobObject(
            raw,
            JobObjectExtendedLimitInformation,
            ptr::from_ref(&limits).cast(),
            size_of_val(&limits) as u32,
        ) == 0
            || AssignProcessToJobObject(raw, child.as_raw_handle()) == 0
        {
            return Err(std::io::Error::last_os_error().into());
        }
        Ok(job)
    }
}
#[cfg(not(windows))]
pub fn guard(_child: &Child) -> Result<()> {
    Ok(())
}
