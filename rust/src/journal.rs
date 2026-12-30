//! Pi-compatible journal. Freehand history is owned by the runtime, not reconstructed here.
use crate::accounts::Route;
use anyhow::{Context, Result, ensure};
use serde_json::{Value, json};
use std::{
    fs::{self, File, OpenOptions},
    io::{BufRead, BufReader, Write},
    path::{Path, PathBuf},
};
use time::{OffsetDateTime, macros::format_description};
use uuid::Uuid;

const TAG: &str = "freehand.orca.v1";
pub const LEVELS: [&str; 5] = ["low", "medium", "high", "xhigh", "max"];

pub fn now() -> i64 {
    (OffsetDateTime::now_utc().unix_timestamp_nanos() / 1_000_000) as i64
}
fn stamp() -> String {
    OffsetDateTime::now_utc()
        .format(format_description!(
            "[year]-[month]-[day]T[hour]:[minute]:[second].[subsecond digits:3]Z"
        ))
        .unwrap()
}
pub fn read(path: &Path) -> Result<Value> {
    let bytes = fs::read(path).context("Cannot read local Freehand configuration")?;
    serde_json::from_slice(bytes.strip_prefix(b"\xef\xbb\xbf").unwrap_or(&bytes))
        .context("Invalid Freehand JSON")
}
pub fn valid_sid(id: &str) -> bool {
    id.len() == 22
        && id.bytes().enumerate().all(|(i, c)| match i {
            8 | 15 => c == b'-',
            16..=21 => c.is_ascii_digit() || (b'a'..=b'f').contains(&c),
            _ => c.is_ascii_digit(),
        })
}
pub fn single_request(current: &Value, previous: &Value) -> bool {
    let before = previous["model_calls"].as_u64().unwrap_or_default();
    current["model_calls"]
        .as_u64()
        .is_some_and(|calls| calls.checked_sub(before) == Some(1))
}

pub fn usage(current: &Value, previous: &Value) -> Value {
    let diff = |k: &str| {
        current[k]
            .as_u64()
            .unwrap_or_default()
            .saturating_sub(previous[k].as_u64().unwrap_or_default())
    };
    let (n, c, w, o) = (
        diff("input_tokens"),
        diff("cached_tokens"),
        diff("cache_write_tokens"),
        diff("output_tokens"),
    );
    let c = c.min(n);
    let w = w.min(n - c);
    let cost = (current["cost_usd"].as_f64().unwrap_or_default()
        - previous["cost_usd"].as_f64().unwrap_or_default())
    .max(0.0);
    json!({"input":n.saturating_sub(c).saturating_sub(w),"output":o,"cacheRead":c,"cacheWrite":w,"totalTokens":n.saturating_add(o),
           "cost":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0,"total":(cost*1e8).round()/1e8}})
}

pub struct Journal {
    pub home: PathBuf,
    pub base: PathBuf,
    pub public_id: String,
    pub account: Option<String>,
    pub cwd: PathBuf,
    pub path: PathBuf,
    pub id: String,
    pub model: String,
    pub level: String,
    pub fork: Value,
    pub sid: Option<String>,
    pub counters: Value,
    pub context_tokens: Option<u64>,
    entries: Vec<Value>,
    file: Option<File>,
    _guard: Option<File>,
}
impl Journal {
    pub fn open(
        base: &Path,
        route: &Route,
        session: Option<&Path>,
        transient: bool,
        fork: Value,
    ) -> Result<Self> {
        let home = route.home.clone();
        let cfg = read(&home.join("config.json"))?;
        let id = Uuid::new_v4().to_string();
        let root = home.join("orca-bridge/sessions");
        let mut path = root.join(format!("{}_{}.jsonl", stamp().replace([':', '.'], "-"), id));
        let cwd = dunce::canonicalize(std::env::current_dir()?)?;
        if let Some(p) = session {
            ensure!(
                p.is_absolute()
                    && p.is_file()
                    && !p.is_symlink()
                    && p.extension().is_some_and(|x| x == "jsonl")
                    && dunce::canonicalize(p)?.parent() == Some(root.as_path())
                    && p.parent() == Some(root.as_path()),
                "Only local Freehand bridge chats can be resumed"
            );
            path = p.to_owned();
        }
        let mut log = Self {
            home,
            base: base.to_owned(),
            account: route.key.clone(),
            public_id: route.id.clone(),
            cwd,
            path,
            id,
            model: cfg["model"].as_str().unwrap_or_default().to_owned(),
            level: cfg["reasoning_effort"]
                .as_str()
                .filter(|x| LEVELS.contains(x))
                .unwrap_or("medium")
                .into(),
            fork,
            sid: None,
            counters: json!({}),
            context_tokens: None,
            entries: Vec::new(),
            file: None,
            _guard: None,
        };
        if !transient {
            fs::create_dir_all(&root)?;
            ensure!(
                dunce::canonicalize(&root)? == root,
                "Unexpected session location"
            );
            let lock = log.path.with_extension("lock");
            ensure!(!lock.is_symlink(), "Invalid session lock");
            let guard = OpenOptions::new()
                .create(true)
                .truncate(false)
                .write(true)
                .read(true)
                .open(lock)?;
            guard
                .try_lock()
                .context("This Freehand chat is already open")?;
            log._guard = Some(guard);
        }
        if session.is_some() {
            log.load()?;
        }
        ensure!(
            !log.model.trim().is_empty() && !log.model.starts_with('-'),
            "Select a model in Freehand first"
        );
        ensure!(
            LEVELS.contains(&log.level.as_str()),
            "Unknown thinking level"
        );
        if !transient {
            if session.is_some() {
                log.file = Some(OpenOptions::new().append(true).open(&log.path)?);
            } else {
                let mut file = File::create_new(&log.path)?;
                let header = json!({"type":"session","bridge":TAG,"version":3,"id":log.id,"timestamp":stamp(),"cwd":log.cwd,"model":log.model,"level":log.level,"account":log.account,"publicModel":log.public_id});
                writeln!(file, "{header}")?;
                log.file = Some(file);
                if !log.fork.is_null() {
                    log.import_fork()?;
                }
            }
        }
        Ok(log)
    }
    pub fn unstarted(&self) -> bool {
        self.sid.is_none()
            && self.fork.is_null()
            && self
                .entries
                .iter()
                .all(|e| e["type"] == "thinking_level_change")
    }
    pub fn discard_empty(mut self) {
        if self.unstarted() && self.file.take().is_some() {
            let _ = fs::remove_file(&self.path);
            self._guard.take();
            let _ = fs::remove_file(self.path.with_extension("lock"));
        }
    }
    fn load(&mut self) -> Result<()> {
        let mut lines = BufReader::new(File::open(&self.path)?).lines();
        let header: Value = serde_json::from_str(&lines.next().context("Empty session")??)?;
        let string = |key: &str| {
            header[key]
                .as_str()
                .map(str::to_owned)
                .context("Invalid session metadata")
        };
        ensure!(
            header["type"] == "session"
                && header["bridge"] == TAG
                && dunce::canonicalize(string("cwd")?)? == self.cwd,
            "Different workspace or unrelated chat"
        );
        self.id = string("id")?;
        self.model = string("model")?;
        ensure!(
            header["account"] == json!(self.account),
            "Account mismatch in session header"
        );
        if self.account.is_some() {
            ensure!(
                header["publicModel"] == self.public_id
                    && read(&self.home.join("config.json"))?["model"] == self.model,
                "Account model mismatch"
            );
        } else {
            self.public_id = self.model.clone();
        }
        self.level = string("level")?;
        let mut legacy_total = false;
        for row in lines {
            let mut e: Value = serde_json::from_str(&row?)?;
            ensure!(
                e["id"].is_string() && &e["parentId"] == self.leaf(),
                "Session history is inconsistent"
            );
            if e["type"] == "custom" && e["customType"] == TAG {
                let id = e["data"]["id"].as_str().context("Invalid session ID")?;
                ensure!(
                    self.sid.as_deref().is_none_or(|s| s == id),
                    "Session ID changed"
                );
                self.sid = Some(id.to_owned());
                let counters = &e["data"]["usage"];
                // Older mirrors put a whole multi-call turn on the next assistant message.
                // Keep billing counters intact, but never replay that total as live context.
                legacy_total = counters.get("input_tokens").is_some()
                    && counters.get("last_context_tokens").is_none()
                    && !single_request(counters, &self.counters);
                self.counters = counters.clone();
            } else if e["type"] == "message" && e["message"]["role"] == "assistant" {
                if legacy_total {
                    e["message"]["usage"] = usage(&Value::Null, &Value::Null);
                }
                legacy_total = false;
            } else if e["customType"] == "freehand.orca.v1.fork" {
                self.fork = e["data"].clone();
            } else if e["type"] == "thinking_level_change" {
                self.level = e["thinkingLevel"]
                    .as_str()
                    .context("Invalid level")?
                    .to_owned();
            }
            self.entries.push(e);
        }
        if let Some(s) = &self.sid {
            self.check_session(s)?;
            self.context_tokens = self.counters["last_context_tokens"]
                .as_u64()
                .filter(|n| *n > 0);
            if self.context_tokens.is_none() {
                // Read only metadata belonging to this already validated native session.
                let path = self.home.join("sessions").join(s).join(".state/meta.json");
                if dunce::canonicalize(&path).is_ok_and(|p| p == path)
                    && path
                        .metadata()
                        .is_ok_and(|m| m.is_file() && m.len() <= 4 * 1024 * 1024)
                {
                    self.context_tokens = read(&path)
                        .ok()
                        .and_then(|v| v["last_context_tokens"].as_u64())
                        .filter(|n| *n > 0);
                }
            }
        }
        Ok(())
    }
    fn import_fork(&mut self) -> Result<()> {
        self.add(json!({"type":"custom","customType":"freehand.orca.v1.fork","data":self.fork}))?;
        for row in self.fork["messages"]
            .as_array()
            .context("Invalid fork history")?
            .clone()
        {
            let mut msg = json!({"role":row["role"],"content":[{"type":"text","text":row["text"]}],"timestamp":now()});
            if msg["role"] == "assistant" {
                msg["provider"] = json!("freehand");
                msg["model"] = json!(self.public_id);
                msg["api"] = json!("freehand-cli");
                msg["stopReason"] = json!("stop");
                msg["usage"] = usage(&Value::Null, &Value::Null);
            }
            self.add(json!({"type":"message","message":msg}))?;
        }
        Ok(())
    }
    pub fn check_session(&self, sid: &str) -> Result<()> {
        ensure!(valid_sid(sid), "Invalid Freehand session ID");
        let p = self.home.join("sessions").join(sid);
        ensure!(
            dunce::canonicalize(&p)? == p,
            "Unexpected runtime session location"
        );
        let work = read(&p.join("config.json"))?;
        let dir = work["workdir"].as_str().context("Missing workspace")?;
        ensure!(
            dunce::canonicalize(dir)? == self.cwd,
            "Freehand session belongs to another workspace"
        );
        Ok(())
    }
    pub fn bind(&mut self, sid: &str, counters: Value) -> Result<()> {
        ensure!(
            self.sid.as_deref().is_none_or(|s| s == sid),
            "Session ID changed"
        );
        if self.sid.is_none() {
            self.check_session(sid)?;
        }
        self.add(json!({"type":"custom","customType":TAG,"data":{"id":sid,"usage":counters}}))?;
        self.sid = Some(sid.to_owned());
        self.counters = counters;
        Ok(())
    }
    pub fn set_level(&mut self, level: &str) -> Result<()> {
        ensure!(LEVELS.contains(&level), "Unsupported reasoning level");
        if self.level != level {
            self.add(json!({"type":"thinking_level_change","thinkingLevel":level}))?;
            self.level = level.to_owned();
        }
        Ok(())
    }
    pub fn add(&mut self, mut e: Value) -> Result<()> {
        e["id"] = json!(&Uuid::new_v4().simple().to_string()[..12]);
        e["parentId"] = self.leaf().clone();
        e["timestamp"] = json!(stamp());
        if let Some(file) = &mut self.file {
            let mut line = serde_json::to_vec(&e)?;
            line.push(b'\n');
            file.write_all(&line)?;
        }
        self.entries.push(e);
        Ok(())
    }
    fn leaf(&self) -> &Value {
        self.entries
            .last()
            .map(|e| &e["id"])
            .unwrap_or(&Value::Null)
    }
    pub fn history(&self, since: &Value) -> Result<Value> {
        let start = if since.is_null() {
            0
        } else {
            self.entries
                .iter()
                .position(|e| &e["id"] == since)
                .context("Unknown entry ID")?
                + 1
        };
        Ok(json!({"entries":&self.entries[start..],"leafId":self.leaf()}))
    }
    pub fn messages(&self) -> Vec<&Value> {
        self.entries
            .iter()
            .filter(|e| e["type"] == "message")
            .map(|e| &e["message"])
            .collect()
    }
    pub fn stats(&self, window: u64) -> Value {
        let m = self.messages();
        let count = |role: &str| m.iter().filter(|v| v["role"] == role).count();
        let mut tokens = usage(&self.counters, &Value::Null);
        let cost = tokens["cost"]["total"].clone();
        tokens["total"] = tokens["totalTokens"].take();
        let map = tokens.as_object_mut().unwrap();
        map.remove("totalTokens");
        map.remove("cost");
        let percent = self
            .context_tokens
            .map(|v| v as f64 * 100.0 / window as f64);
        json!({"contextUsage":{"tokens":self.context_tokens,"contextWindow":window,"percent":percent},
               "sessionFile":self.path,"sessionId":self.id,"tokens":tokens,"cost":cost,"userMessages":count("user"),"assistantMessages":count("assistant"),"totalMessages":m.len(),"toolCalls":self.counters["tool_calls"].as_u64().unwrap_or_default(),"toolResults":count("toolResult")})
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn ids_are_local() {
        assert!(valid_sid("20261229-000000-ffcc22"));
        for id in [
            "..",
            "20261229-000000-../abc",
            "20261229-000000-ABC123",
            "20261229-000000-ffcc22/",
        ] {
            assert!(!valid_sid(id));
        }
    }
    #[test]
    fn accounting() {
        let v = usage(
            &json!({"input_tokens":15,"cached_tokens":2,"cache_write_tokens":1,"output_tokens":4}),
            &json!({"input_tokens":2,"output_tokens":1}),
        );
        assert_eq!(v["totalTokens"], 16);
        assert_eq!(v["input"], 10);
    }
}
