//! Rust Pi JSONL endpoint. One owner for the journal, live turn, and pending messages.
mod accounts;
use accounts::{Catalog, Route};
mod events;
mod journal;
mod worker;
use anyhow::{Context, Result, bail, ensure};
use clap::Parser;
use events::{Input, Turn};
use journal::{Journal, LEVELS};
use serde::Serialize;
use serde_json::{Value, json};
use std::{
    collections::VecDeque,
    env,
    io::{self, BufRead, Write},
    path::PathBuf,
    process::ExitCode,
    thread,
};
use tokio::{
    sync::mpsc,
    time::{Instant, sleep_until},
};
use uuid::Uuid;
use worker::Worker;

#[derive(Debug, clap::Args, Serialize)]
struct Options {
    #[arg(long)]
    extension: Vec<String>,
    #[arg(long)]
    skill: Vec<String>,
    #[arg(long)]
    append_system_prompt: Vec<String>,
    #[arg(long)]
    agent_dir: Vec<String>,
    #[arg(long)]
    no_skills: bool,
    #[arg(long)]
    no_extensions: bool,
    #[arg(long)]
    no_mcp: bool,
    #[arg(long)]
    no_context_files: bool,
}
#[derive(Parser)]
#[command(about = "FreehandOrca · experimental Rust Pi RPC host")]
struct Args {
    #[arg(long,value_parser=["rpc"])]
    mode: String,
    #[arg(long)]
    session: Option<PathBuf>,
    #[arg(long)]
    fork: Option<PathBuf>,
    #[arg(long)]
    model: Option<String>,
    #[arg(long,value_parser=["freehand"])]
    provider: Option<String>,
    #[arg(long)]
    thinking: Option<String>,
    #[arg(long)]
    no_session: bool,
    #[arg(long)]
    offline: bool,
    #[arg(long)]
    session_dir: Vec<String>,
    #[arg(long)]
    no_tools: bool,
    #[arg(short, long)]
    tools: Option<String>,
    #[arg(long)]
    no_builtin_tools: bool,
    #[arg(long)]
    exclude_tools: Option<String>,
    #[command(flatten)]
    options: Options,
}
impl Args {
    fn readonly(&self) -> bool {
        self.no_session
            || self.no_tools
            || self.no_builtin_tools
            || self.tools.is_some()
            || self.exclude_tools.is_some()
    }
}
fn emit(v: Value) -> Result<()> {
    let mut out = io::stdout().lock();
    serde_json::to_writer(&mut out, &v)?;
    out.write_all(b"\n")?;
    out.flush()?;
    Ok(())
}
fn notify(message: String) -> Result<()> {
    emit(
        json!({"type":"extension_ui_request","id":Uuid::new_v4().simple().to_string(),"method":"notify","notifyType":"warning","message":message}),
    )
}
fn model(route: &Route, catalog: &Value, multi: bool) -> Value {
    let meta = &catalog["models"][&route.raw];
    let vision = meta["input_modalities"]
        .as_array()
        .is_none_or(|v| v.iter().any(|m| m == "image"));
    let title = meta["display_name"].as_str().unwrap_or(&route.raw);
    let suffix = if multi {
        format!(" · {}", route.name)
    } else {
        String::new()
    };
    let mut levels = json!({"off":null,"minimal":null});
    for level in LEVELS {
        levels[level] = json!(level);
    }
    json!({"id":route.id,"name":format!("Freehand · {title}{suffix}"),"provider":"freehand","api":"freehand-cli","baseUrl":"local://freehand",
        "input":if vision {vec!["text","image"]}else{vec!["text"]},"reasoning":true,"thinkingLevelMap":levels,
        "contextWindow":meta["context_window"].as_u64().filter(|n| *n>0).unwrap_or(128000),"maxTokens":meta["max_output_tokens"].as_u64().unwrap_or(16384),
        "cost":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0}})
}
struct Active {
    worker: Worker,
    turn: Turn,
}
struct Bridge {
    args: Args,
    base: PathBuf,
    log: Journal,
    model: Value,
    pending: VecDeque<Input>,
    active: Option<Active>,
    model_rejected: bool,
}
impl Bridge {
    async fn open(home: PathBuf, args: Args) -> Result<Self> {
        let base = home;
        let routes = Catalog::read(&base)?;
        let mut route = routes.select(
            args.model.as_deref(),
            args.session.as_deref().or(args.fork.as_deref()),
        )?;
        let home = route.home.clone();
        let fork = if let Some(path) = &args.fork {
            ensure!(
                !args.no_session && !args.options.no_context_files && args.session.is_none(),
                "A fork needs an independent, persistent chat with project context"
            );
            Worker::one_shot(
                &home,
                json!({"op":"fork","path":path,"base":base,"account":route.key}),
                "fork",
            )
            .await?
        } else {
            Value::Null
        };
        let mut log = Journal::open(
            &base,
            &route,
            args.session.as_deref(),
            args.no_session,
            fork,
        )?;
        if route.key.is_none() && log.model != route.raw {
            route.raw = log.model.clone();
            route.id = log.model.clone();
        }
        if let Some(m) = &args.model {
            ensure!(
                m == &route.id || m == &format!("freehand/{}", route.id),
                "Model does not match the Freehand session"
            );
        }
        if let Some(level) = &args.thinking {
            log.set_level(level)?;
        }
        Ok(Self {
            model: model(
                &route,
                &journal::read(&base.join("models.json")).unwrap_or_default(),
                routes.routes.len() > 1,
            ),
            base,
            args,
            log,
            pending: VecDeque::new(),
            active: None,
            model_rejected: false,
        })
    }
    fn state(&self) -> Value {
        json!({"model":self.model,"thinkingLevel":self.log.level,"isStreaming":self.active.is_some(),"isCompacting":false,
         "steeringMode":"one-at-a-time","followUpMode":"one-at-a-time","sessionFile":self.log.path,"sessionId":self.log.id,
         "autoCompactionEnabled":false,"messageCount":self.log.messages().len(),"pendingMessageCount":self.pending.len()})
    }
    fn clear(&mut self) -> Value {
        let mut steer = vec![];
        let mut follow = vec![];
        self.pending.retain(|v| {
            if v.inflight {
                return true;
            }
            if v.steer {
                steer.push(v.text.clone());
            } else {
                follow.push(v.text.clone());
            }
            false
        });
        json!({"steer":steer,"followUp":follow})
    }
    async fn abort(&mut self) {
        self.clear();
        if let Some(a) = self.active.as_mut() {
            a.worker.cancel().await;
        }
    }
    async fn flush(&mut self) -> Result<()> {
        if let Some(Active { worker, .. }) = &mut self.active
            && worker.ready
            && worker.deadline.is_none()
        {
            for item in &mut self.pending {
                if item.steer && !item.inflight {
                    worker.send(item.command("steer")).await?;
                    item.inflight = true;
                }
            }
        }
        Ok(())
    }
    async fn start(&mut self, mut worker: Worker, item: Input) -> Result<()> {
        let turn = Turn::begin(&mut self.log, &item)?;
        if !worker.skipped.is_empty() {
            notify(format!(
                "Unapproved Pi MCP entries skipped: {}",
                worker
                    .skipped
                    .join(", ")
                    .chars()
                    .take(240)
                    .collect::<String>()
            ))?;
        }
        let sent = worker.send(item.command("start")).await;
        self.active = Some(Active { worker, turn });
        sent
    }
    async fn finish(&mut self, err: Option<String>) -> Result<()> {
        let Active { mut worker, turn } = self.active.take().context("No active turn")?;
        let exit = worker.finish(err.is_some()).await;
        let problem = err.or_else(|| exit.err().map(|e| e.to_string()));
        let status = turn.finish(&mut self.log, worker.deadline.is_some(), problem)?;
        if status == "stop" {
            // Lost acknowledgement is not permission to replay a steering message as a new prompt.
            if self.pending.iter().any(|x| x.inflight) {
                self.pending.retain(|x| !x.inflight);
                notify("Unconfirmed live message was not retried. Check the conversation.".into())?;
            }
            if let Some(next) = self.pending.pop_front() {
                match Worker::prepare(&self.log, &self.args).await {
                    Ok(worker) => {
                        if let Err(e) = self.start(worker, next).await {
                            let mut a = self.active.take().context("Cannot start queued turn")?;
                            let _ = a.worker.finish(true).await;
                            a.turn.finish(&mut self.log, false, Some(e.to_string()))?;
                        } else {
                            return Ok(());
                        }
                    }
                    Err(e) => notify(format!("Queued message not sent: {e}"))?,
                }
            }
        }
        if !self.pending.is_empty() {
            notify("Turn stopped. Pending input not sent.".into())?;
            self.pending.clear();
        }
        emit(json!({"type":"agent_settled","aborted":status=="aborted"}))
    }
    async fn event(&mut self, e: Value) -> Result<()> {
        let a = self.active.as_mut().context("Unexpected event")?;
        if e["type"] == "policy" {
            return Ok(());
        } // late response to a timed-out check
        if e["type"] == "worker_ready" {
            ensure!(!a.worker.ready, "Repeated ready event");
            a.worker.ready = true;
            if a.worker.deadline.is_some() {
                a.worker.send(json!({"op":"abort"})).await?;
            } else {
                self.flush().await?;
            }
            Ok(())
        } else {
            a.turn.event(&mut self.log, &mut self.pending, e)
        }
    }
    // Keep the input local until the running worker has rechecked project permissions.
    // Process intervening model events normally rather than losing or reordering them.
    async fn authorize_live(&mut self) -> Result<bool> {
        let a = self.active.as_mut().context("No active worker")?;
        if a.turn.ended() {
            return Ok(false);
        }
        if !a.worker.trusted && self.log.account.is_none() {
            return Ok(true);
        }
        if !a.worker.ready {
            Worker::one_shot(
                &self.log.home,
                json!({"op":"check","base":self.base,"account":self.log.account,"trusted":a.worker.trusted}),
                "ok",
            )
            .await?;
            return Ok(true);
        }
        let ticket = Uuid::new_v4().simple().to_string();
        if a.worker
            .send(json!({"op":"check","ticket":ticket}))
            .await
            .is_err()
        {
            return Ok(false);
        }
        let until = Instant::now() + std::time::Duration::from_secs(10);
        loop {
            let a = self.active.as_mut().context("Missing active worker")?;
            let frame = tokio::time::timeout_at(until, a.worker.next())
                .await
                .context("Project check timed out")??;
            let Some(frame) = frame else {
                return Ok(false);
            };
            if frame["type"] == "policy" {
                if frame["ticket"] != ticket {
                    continue;
                }
                ensure!(frame["trusted"] == true, "TRUST_REVOKED: Start a new chat");
                return Ok(true);
            }
            self.event(frame).await?;
            if self.active.as_ref().is_some_and(|a| a.turn.ended()) {
                return Ok(false);
            }
        }
    }
    async fn handle(
        &mut self,
        op: &str,
        req: &Value,
        start: &mut Option<(Worker, Input)>,
    ) -> Result<Value> {
        Ok(match op {
            "get_state" => self.state(),
            "get_session_stats" => self
                .log
                .stats(self.model["contextWindow"].as_u64().unwrap_or(128000)),
            "get_available_models" => {
                let catalog = Catalog::read(&self.base)?;
                let data = journal::read(&self.base.join("models.json")).unwrap_or_default();
                let models = catalog
                    .routes
                    .iter()
                    .map(|r| model(r, &data, catalog.routes.len() > 1))
                    .collect::<Vec<_>>();
                json!({"models":models})
            }
            "get_available_thinking_levels" => json!({"levels":LEVELS}),
            "get_entries" => self.log.history(&req["since"])?,
            "get_messages" => json!({"messages":self.log.messages()}),
            "get_commands" => json!({"commands":[]}),
            "clear_queue" => self.clear(),
            "abort" => {
                self.abort().await;
                Value::Null
            }
            "prompt" | "steer" | "follow_up" => {
                ensure!(
                    !self.args.readonly(),
                    "Freehand requires an unrestricted persistent chat. No task was sent."
                );
                ensure!(
                    !self.model_rejected,
                    "Last model selection failed. Select a valid account before sending."
                );
                let mut item = Input::parse(req, &self.model)?;
                if let Some(a) = &self.active {
                    ensure!(
                        a.worker.deadline.is_none() && self.pending.len() < 16,
                        "Turn stopping or queue full"
                    );
                    if !self.authorize_live().await? {
                        // The turn completed during the check. This item was never sent.
                        item.steer = false;
                    }
                    self.pending.push_back(item);
                    json!({"disposition":"queued"})
                } else {
                    *start = Some((Worker::prepare(&self.log, &self.args).await?, item));
                    json!({"disposition":"started"})
                }
            }
            "set_model" => {
                self.model_rejected = true;
                ensure!(
                    self.active.is_none() && req["provider"] == "freehand",
                    "Model unavailable or already busy"
                );
                let id = req["modelId"].as_str().context("Missing model ID")?;
                if id != self.log.public_id {
                    ensure!(
                        self.args.session.is_none()
                            && self.args.fork.is_none()
                            && self.log.unstarted(),
                        "Account pinned. Please start a new chat."
                    );
                    let catalog = Catalog::read(&self.base)?;
                    let route = catalog.select(Some(id), None)?;
                    let mut next =
                        Journal::open(&self.base, &route, None, self.args.no_session, Value::Null)?;
                    next.set_level(&self.log.level)?;
                    let old = std::mem::replace(&mut self.log, next);
                    old.discard_empty();
                    self.model = model(
                        &route,
                        &journal::read(&self.base.join("models.json")).unwrap_or_default(),
                        catalog.routes.len() > 1,
                    );
                }
                self.model_rejected = false;
                self.model.clone()
            }
            "set_thinking_level" => {
                ensure!(self.active.is_none(), "Wait for the turn to end");
                self.log
                    .set_level(req["level"].as_str().context("Expected level")?)?;
                Value::Null
            }
            _ => bail!("Unsupported RPC operation"),
        })
    }
    async fn dispatch(&mut self, raw: Vec<u8>) -> Result<()> {
        let req = match serde_json::from_slice::<Value>(&raw) {
            Ok(v) if v.is_object() => v,
            _ => {
                return emit(
                    json!({"type":"response","command":"parse","success":false,"error":"Invalid JSONL record"}),
                );
            }
        };
        let op = req["type"].as_str().unwrap_or("");
        let mut start = None;
        let result = self.handle(op, &req, &mut start).await;
        let mut reply = json!({"type":"response","command":op,"success":result.is_ok()});
        if let Some(id) = req.get("id") {
            reply["id"] = id.clone();
        }
        let queued = match result {
            Ok(data) => {
                let q = data["disposition"] == "queued";
                if !data.is_null() {
                    reply["data"] = data;
                }
                q
            }
            Err(e) => {
                reply["error"] = json!(e.to_string());
                false
            }
        };
        emit(reply)?;
        let action = if let Some((worker, item)) = start {
            self.start(worker, item).await
        } else if queued {
            self.flush().await
        } else {
            Ok(())
        };
        if let Err(e) = action {
            self.finish(Some(e.to_string())).await?;
        }
        Ok(())
    }
    async fn serve(&mut self) -> Result<()> {
        // Dedicated blocking reader: Windows console reads cannot be cancelled by dropping a Tokio task.
        let (tx, mut rx) = mpsc::channel(4);
        thread::spawn(move || {
            let mut stdin = io::stdin().lock();
            loop {
                let mut buf = Vec::new();
                if !matches!(stdin.read_until(b'\n',&mut buf),Ok(n) if n>0)
                    || tx.blocking_send(buf).is_err()
                {
                    break;
                }
            }
        });
        let mut closed = false;
        loop {
            let Some(a) = &mut self.active else {
                if closed {
                    break;
                }
                let Some(line) = rx.recv().await else { break };
                self.dispatch(line).await?;
                continue;
            };
            let deadline = a.worker.deadline;
            tokio::select! {
                req=rx.recv(),if !closed=>match req {Some(line)=>self.dispatch(line).await?,None=>{closed=true;self.abort().await;}},
                frame=a.worker.next()=>match frame {
                    Ok(Some(e))=>if let Err(err)=self.event(e).await {self.finish(Some(err.to_string())).await?;},
                    Ok(None)=>self.finish(None).await?, Err(e)=>self.finish(Some(e.to_string())).await?,
                },
                _=sleep_until(deadline.unwrap_or_else(Instant::now)),if deadline.is_some()=>self.finish(Some("Cancel timeout".into())).await?,
            }
        }
        Ok(())
    }
}
#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<ExitCode> {
    let mut args: Vec<_> = env::args().collect();
    if args.len() == 2 && matches!(args[1].as_str(), "-v" | "--version") {
        println!("{}", env!("CARGO_PKG_VERSION"));
        return Ok(ExitCode::SUCCESS);
    }
    if args.get(1).is_some_and(|a| a == "account")
        && (args.len() == 2 || args.iter().any(|a| matches!(a.as_str(), "-h" | "--help")))
    {
        println!(
            "FreehandOrca account <action> [name] [--json]\n  list | status | sessions NAME\n  add NAME       Sign in with ChatGPT in a new isolated profile\n  login NAME     Reauthorize the same account\n  use NAME       Set the default for new chats (desktop = original settings)\n  remove NAME    Disable routing; retain login and history\n  enable NAME    Restore routing after checking the login"
        );
        return Ok(ExitCode::SUCCESS);
    }
    let home = env::var_os("FREEHAND_HOME")
        .filter(|s| !s.is_empty())
        .map(PathBuf::from)
        .or_else(|| env::home_dir().map(|d| d.join(".freehand")))
        .context("Set FREEHAND_HOME")?;
    let home = dunce::canonicalize(home).context("Freehand is not configured")?;
    if matches!(
        args.get(1).map(String::as_str),
        Some(
            "account"
                | "--doctor"
                | "--orca-trust"
                | "--check-project"
                | "--approve-extension"
                | "--approve-mcp"
                | "--approvals"
                | "--revoke"
                | "--diagnostics"
                | "--locate"
                | "--set-freehand"
        )
    ) {
        return Ok(if worker::manage(&home, &args[1..]).await? {
            ExitCode::SUCCESS
        } else {
            ExitCode::FAILURE
        });
    }
    for s in &mut args {
        match s.as_str() {
            "-nt" => *s = "--no-tools".into(),
            "-nbt" => *s = "--no-builtin-tools".into(),
            "-xt" => *s = "--exclude-tools".into(),
            _ => {}
        }
    }
    let mut bridge = Bridge::open(home, Args::parse_from(args)).await?;
    bridge.serve().await?;
    Ok(ExitCode::SUCCESS)
}
