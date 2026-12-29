//! Smoke tests never send a prompt and never use real conversation files.
use crate::child;
use anyhow::{Context, Result, bail, ensure};
use serde_json::Value;
use std::{
    fs,
    io::{Read, Write},
    path::Path,
    process::Stdio,
    thread,
    time::{Duration, Instant},
};
fn run(exe: &Path, dir: &Path, args: &[&str], input: &[u8]) -> Result<Vec<u8>> {
    let output = tempfile::tempfile_in(dir)?;
    let mut proc = child::command(exe)
        .args(args)
        .current_dir(dir)
        .env("FREEHAND_HOME", dir)
        .env_remove("FREEHAND_SESSION")
        .env("PYINSTALLER_RESET_ENVIRONMENT", "1")
        .stdin(Stdio::piped())
        .stdout(output.try_clone()?)
        .stderr(Stdio::null())
        .spawn()?;
    let _guard = child::guard(&proc).inspect_err(|_| {
        let _ = proc.kill();
        let _ = proc.wait();
    })?;
    proc.stdin
        .take()
        .context("Missing probe input")?
        .write_all(input)?;
    let start = Instant::now();
    loop {
        if let Some(code) = proc.try_wait()? {
            ensure!(code.success(), "Candidate failed {}", args[0]);
            break;
        }
        if start.elapsed() > Duration::from_secs(25) {
            let _ = proc.kill();
            let _ = proc.wait();
            bail!("Candidate timed out")
        }
        thread::sleep(Duration::from_millis(20));
    }
    use std::io::Seek;
    let mut file = output;
    file.rewind()?;
    let mut bytes = vec![];
    file.take(1_048_576).read_to_end(&mut bytes)?;
    Ok(bytes)
}
pub fn smoke(exe: &Path, version: &str) -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let dir = tmp.path();
    fs::write(dir.join("config.json"), br#"{"model":"offline-probe"}"#)?;
    let raw = run(exe, dir, &["--version"], b"")?;
    ensure!(
        std::str::from_utf8(&raw)?.trim() == &version[1..],
        "Executable version mismatch"
    );
    let response: Value = serde_json::from_slice(&run(
        exe,
        dir,
        &["--mode", "rpc", "--no-tools", "--no-mcp", "--no-session"],
        b"{\"type\":\"get_available_models\",\"id\":\"probe\"}\n",
    )?)?;
    let model = &response["data"]["models"][0];
    ensure!(
        response["success"] == true
            && response["id"] == "probe"
            && model["id"] == "offline-probe"
            && model["provider"] == "freehand",
        "Candidate RPC unavailable"
    );
    if !version.starts_with("v1.") {
        let a: Value = serde_json::from_slice(&run(exe, dir, &["--approvals", "--json"], b"")?)?;
        ensure!(
            a["extensions"].is_array() && a["mcp"].is_object(),
            "Candidate runtime unavailable"
        );
    }
    Ok(())
}
