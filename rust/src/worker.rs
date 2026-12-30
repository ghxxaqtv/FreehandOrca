//! One child per turn. Only the adjacent, packaged runtime may handle user content.
use crate::{Args, journal::Journal};
use anyhow::{Context, Result, bail, ensure};
use serde_json::{Value, json};
use std::{
    env,
    path::{Path, PathBuf},
    process::Stdio,
    time::Duration,
};
use tokio::{
    io::{AsyncBufReadExt, AsyncWriteExt, BufReader, Lines},
    process::{Child, ChildStdin, ChildStdout, Command},
    time::{Instant, timeout},
};

const SETUP_TIMEOUT: Duration = Duration::from_secs(32);
const GRACE: Duration = Duration::from_secs(12);
fn adapter() -> Result<PathBuf> {
    let exe = dunce::canonicalize(env::current_exe()?)?;
    let path = exe
        .parent()
        .context("Missing executable directory")?
        .join("FreehandRuntime/FreehandRuntime.exe");
    ensure!(
        path.is_file() && dunce::canonicalize(&path)? == path,
        "Cannot locate trusted FreehandRuntime next to this executable"
    );
    Ok(path)
}
fn command(home: &Path) -> Result<Command> {
    let mut cmd = Command::new(adapter()?);
    cmd.env("FREEHAND_HOME", home)
        .env("PYTHONUTF8", "1")
        .env("PYINSTALLER_RESET_ENVIRONMENT", "1")
        .env_remove("FREEHAND_SESSION");
    // Only the two inputs required for extension/MCP authorization reach preflight.
    // adapter.py removes both before invoking the Freehand runtime.
    for (key, _) in env::vars_os() {
        let name = key.to_string_lossy().to_ascii_uppercase();
        if (name.starts_with("PI_")
            || name.starts_with("ORCA_PI_")
            || name.starts_with("FREEHAND_SESSION"))
            && !matches!(
                name.as_str(),
                "PI_CODING_AGENT_DIR" | "ORCA_PI_BACKGROUND_WORK_DIR"
            )
        {
            cmd.env_remove(key);
        }
    }
    cmd.kill_on_drop(true);
    #[cfg(windows)]
    cmd.creation_flags(0x08000000);
    Ok(cmd)
}

pub async fn manage(home: &Path, args: &[String]) -> Result<bool> {
    let mut cmd = command(home)?;
    let login = args.first().is_some_and(|v| v == "account")
        && matches!(args.get(1).map(String::as_str), Some("add" | "login"));
    // Tokio Command::output forces stderr into a pipe, hiding interactive browser-login hints.
    let child = cmd
        .args(args)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(if login {
            Stdio::inherit()
        } else {
            Stdio::null()
        })
        .spawn()?;
    let output = timeout(
        Duration::from_secs(if login { 660 } else { 65 }),
        child.wait_with_output(),
    )
    .await??;
    let mut report: Value = serde_json::from_slice(&output.stdout)
        .context("Invalid maintenance command or runtime response")?;
    if args.iter().any(|v| v == "--doctor") {
        report["bridge"] = json!(env!("CARGO_PKG_VERSION"));
        report["transport"] = json!("rust-rpc");
    }
    if args.iter().any(|v| v == "--json") {
        println!("{report}");
    } else {
        println!("{}", serde_json::to_string_pretty(&report)?);
    }
    Ok(output.status.success())
}

pub struct Worker {
    child: Child,
    input: ChildStdin,
    lines: Lines<BufReader<ChildStdout>>,
    pub trusted: bool,
    pub ready: bool,
    pub skipped: Vec<String>,
    pub deadline: Option<Instant>,
}
impl Worker {
    async fn launch(home: &Path, body: Value) -> Result<(Self, Value)> {
        let mut cmd = command(home)?;
        cmd.arg("--ipc")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped());
        if env::var("FH_BRIDGE_TEST_TRACE").as_deref() != Ok("1") {
            cmd.stderr(Stdio::null());
        }
        let mut child = cmd.spawn()?;
        let input = child.stdin.take().context("No runtime input")?;
        let lines = BufReader::new(child.stdout.take().context("No runtime output")?).lines();
        let mut w = Self {
            child,
            input,
            lines,
            trusted: false,
            ready: false,
            skipped: vec![],
            deadline: None,
        };
        w.send(body).await?;
        let first = timeout(SETUP_TIMEOUT, w.next())
            .await
            .context("Runtime handshake timeout")??
            .context("Runtime quit before preflight")?;
        if first["type"] == "denied" {
            bail!(
                "{}: Freehand preflight denied; no task sent",
                first["code"].as_str().unwrap_or("DENIED")
            );
        }
        Ok((w, first))
    }
    pub async fn one_shot(home: &Path, body: Value, expected: &str) -> Result<Value> {
        let (mut worker, result) = Self::launch(home, body).await?;
        ensure!(
            result["type"] == expected
                && timeout(Duration::from_secs(4), worker.child.wait())
                    .await??
                    .success(),
            "Failed context check"
        );
        Ok(result["data"].clone())
    }
    pub async fn prepare(log: &Journal, args: &Args) -> Result<Self> {
        if let Some(s) = &log.sid {
            log.check_session(s)?;
        }
        if log.account.is_some() {
            let check = crate::accounts::Catalog::read(&log.base)?
                .select(Some(&log.public_id), Some(&log.path))?;
            ensure!(
                check.key == log.account && check.raw == log.model,
                "Account registration changed"
            );
        }
        let req = json!({"op":"prepare","account":log.account,"base":log.base,"protocol":1,"sid":log.sid,"file":log.path,"id":log.id,"model":log.model,"level":log.level,"fork":if log.sid.is_none(){&log.fork}else{&Value::Null},"options":args.options});
        let (mut worker, r) = Self::launch(&log.home, req).await?;
        ensure!(
            r["type"] == "accepted" && r["protocol"] == 1,
            "Incompatible runtime handshake"
        );
        worker.trusted = r["trusted"].as_bool().context("Missing trust decision")?;
        worker.skipped = serde_json::from_value(r["skipped"].clone())?;
        Ok(worker)
    }
    pub async fn send(&mut self, body: Value) -> Result<()> {
        let mut data = serde_json::to_vec(&body)?;
        data.push(b'\n');
        timeout(Duration::from_secs(8), self.input.write_all(&data))
            .await
            .context("Worker pipe timeout")??;
        Ok(())
    }
    // next_line is cancellation-safe when the other branch wins tokio::select!.
    pub async fn next(&mut self) -> Result<Option<Value>> {
        let Some(line) = self.lines.next_line().await? else {
            return Ok(None);
        };
        Ok(Some(
            serde_json::from_str(&line).context("Invalid worker event")?,
        ))
    }
    pub async fn cancel(&mut self) {
        if self.deadline.is_none() {
            self.deadline = Some(Instant::now() + GRACE);
            if self.ready {
                let _ = self.send(json!({"op":"abort"})).await;
            }
        }
    }
    pub async fn finish(&mut self, force: bool) -> Result<()> {
        let stop = force
            || timeout(Duration::from_secs(3), self.child.wait())
                .await
                .is_err();
        if stop && let Some(id) = self.child.id() {
            #[cfg(windows)]
            if let Some(system) = env::var_os("SystemRoot") {
                let mut kill = Command::new(Path::new(&system).join("System32/taskkill.exe"));
                kill.creation_flags(0x08000000)
                    .args(["/PID", &id.to_string(), "/T", "/F"])
                    .stdin(Stdio::null())
                    .stdout(Stdio::null())
                    .stderr(Stdio::null());
                let _ = timeout(Duration::from_secs(5), kill.status()).await;
            }
            let _ = self.child.kill().await;
        }
        let status = self.child.wait().await?;
        ensure!(
            status.success(),
            "Runtime exited before successful completion"
        );
        Ok(())
    }
}
