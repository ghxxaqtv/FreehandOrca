//! Translate events, never execute reported tools or expose raw tool output.
use crate::{
    emit,
    journal::{Journal, now, single_request, usage},
};
use anyhow::{Context, Result, ensure};
use base64::{Engine, engine::general_purpose::STANDARD};
use serde_json::{Value, json};
use std::collections::VecDeque;
use uuid::Uuid;

const MAX_BYTES: usize = 16 * 1024 * 1024;
fn images(v: &Value) -> Result<Vec<Value>> {
    if v.is_null() {
        return Ok(Vec::new());
    }
    let list = v
        .as_array()
        .filter(|l| l.len() <= 8)
        .context("Expected up to 8 images")?;
    let mut parts = Vec::new();
    let mut total = 0;
    for x in list {
        let encoded = x["data"].as_str().context("Expected base64 image data")?;
        ensure!(
            x["type"] == "image" && encoded.len() <= MAX_BYTES * 4 / 3 + 4,
            "Invalid image"
        );
        let b = STANDARD.decode(encoded).context("Malformed image")?;
        total += b.len();
        let ok = match x["mimeType"].as_str() {
            Some("image/png") => {
                b.starts_with(b"\x89PNG\r\n\x1a\n")
                    && b[b.len().saturating_sub(16)..]
                        .windows(4)
                        .any(|w| w == b"IEND")
            }
            Some("image/jpeg") => b.starts_with(b"\xff\xd8\xff") && b.ends_with(b"\xff\xd9"),
            Some("image/webp") => b.starts_with(b"RIFF") && b.get(8..12) == Some(b"WEBP"),
            Some("image/gif") => {
                (b.starts_with(b"GIF87a") || b.starts_with(b"GIF89a")) && b.ends_with(b";")
            }
            _ => false,
        };
        ensure!(ok && total <= MAX_BYTES, "Invalid image format or size");
        parts.push(json!({"type":"image","data":encoded,"mimeType":x["mimeType"]}));
    }
    Ok(parts)
}

pub struct Input {
    pub text: String,
    pub images: Vec<Value>,
    pub steer: bool,
    pub ticket: String,
    pub inflight: bool,
}
impl Input {
    pub fn parse(req: &Value, model: &Value) -> Result<Self> {
        let text = match req.get("message") {
            Some(t) => t.as_str().context("Expected a string")?,
            None => "",
        };
        let images = images(&req["images"])?;
        ensure!(
            !text.trim().is_empty() || !images.is_empty(),
            "Expected text or images"
        );
        ensure!(
            images.is_empty()
                || model["input"]
                    .as_array()
                    .is_some_and(|x| x.iter().any(|s| s == "image")),
            "This model does not support images"
        );
        let steer = match req["type"].as_str() {
            Some("steer") => true,
            Some("follow_up") => false,
            _ => match req.get("streamingBehavior") {
                None => false,
                Some(v) if v == "steer" => true,
                Some(v) if v == "followUp" => false,
                _ => anyhow::bail!("Expected steer or followUp"),
            },
        };
        Ok(Self {
            text: text.into(),
            images,
            steer,
            ticket: Uuid::new_v4().simple().to_string(),
            inflight: false,
        })
    }
    pub fn command(&self, op: &str) -> Value {
        json!({"op":op,"ticket":self.ticket,"text":self.text,"images":self.images})
    }
}

/// Only fixed labels and the native exit code leave the worker boundary for Pi history.
/// A command can print arbitrary text resembling an exit marker, so use the final line only.
fn tool_status(name: &str, raw: &str, interrupted: bool) -> (bool, String) {
    if interrupted {
        return (true, "Interrupted".into());
    }
    let tail = raw.trim_end().lines().next_back().unwrap_or_default();
    if name == "bash" {
        if tail.starts_with("[killed after ") && tail.ends_with("s timeout]") {
            return (true, "命令超时，已停止".into());
        }
        if let Some(code) = tail
            .strip_prefix("[exit ")
            .and_then(|s| s.strip_suffix(']'))
            .and_then(|s| s.split(',').next())
            .and_then(|v| v.parse::<i64>().ok())
        {
            let lower = raw.to_ascii_lowercase();
            let hint = if code == 0 {
                ""
            } else if lower.contains("permission denied")
                || lower.contains("access is denied")
                || lower.contains("拒绝访问")
            {
                " · 访问被拒绝"
            } else if lower.contains("command not found") || lower.contains("is not recognized as")
            {
                " · 找不到命令"
            } else if lower.contains("no such file or directory")
                || lower.contains("cannot find the path")
            {
                " · 找不到文件或目录"
            } else if lower.contains("unknown option") || lower.contains("unrecognized option") {
                " · 不支持的选项"
            } else {
                ""
            };
            return (code != 0, format!("Exit {code}{hint}"));
        }
        if raw.contains("nothing was run") || raw.starts_with("bash: arguments are not valid JSON")
        {
            return (true, "命令参数无效，未执行".into());
        }
        // Native shell execution always appends an exit or timeout marker in 0.2.1.
        return (true, "未收到命令退出状态".into());
    }
    if raw.starts_with(&format!("{name}: operation failed ("))
        || raw.starts_with("bash: the tool call failed (")
    {
        return (true, "工具执行失败".into());
    }
    (false, "Finished".into())
}

struct Tool {
    id: String,
    name: String,
    label: String,
    start: i64,
    assistant: Value,
}
#[derive(Default)]
pub struct Turn {
    messages: Vec<Value>,
    reply: Option<Value>,
    text: String,
    tools: Vec<Tool>,
    response_usage: Value,
    seen: bool,
    result: Option<Value>,
    rollback: Option<Value>,
}
impl Turn {
    pub fn ended(&self) -> bool {
        self.result.is_some()
    }
    pub fn begin(log: &mut Journal, input: &Input) -> Result<Self> {
        let mut turn = Self {
            response_usage: usage(&Value::Null, &Value::Null),
            ..Self::default()
        };
        emit(json!({"type":"agent_start"}))?;
        emit(json!({"type":"turn_start"}))?;
        turn.user(log, input)?;
        Ok(turn)
    }
    fn message(&mut self, log: &mut Journal, msg: Value) -> Result<()> {
        log.add(json!({"type":"message","message":msg}))?;
        emit(json!({"type":"message_end","message":msg}))?;
        self.messages.push(msg);
        Ok(())
    }
    fn user(&mut self, log: &mut Journal, item: &Input) -> Result<()> {
        let mut content = vec![];
        if !item.text.is_empty() {
            content.push(json!({"type":"text","text":item.text}));
        }
        content.extend(item.images.iter().cloned());
        let m = json!({"role":"user","content":content,"timestamp":now()});
        emit(json!({"type":"message_start","message":m}))?;
        self.message(log, m)
    }
    fn start(&mut self, log: &Journal) -> Result<()> {
        if self.reply.is_none() {
            let m = json!({"role":"assistant","content":[],"timestamp":now(),"provider":"freehand","model":log.public_id,"api":"freehand-cli","thinkingLevel":log.level,"stopReason":"pending","usage":self.response_usage});
            emit(json!({"type":"message_start","message":m}))?;
            self.reply = Some(m);
        }
        Ok(())
    }
    fn update(&self, event: Value) -> Result<()> {
        emit(
            json!({"type":"message_update","usage":self.response_usage,"assistantMessageEvent":event}),
        )
    }
    fn delta(&mut self, log: &Journal, s: &str) -> Result<()> {
        if s.is_empty() {
            return Ok(());
        }
        self.start(log)?;
        if self.text.is_empty() {
            self.update(json!({"type":"text_start","contentIndex":0}))?;
        }
        self.text.push_str(s);
        self.update(json!({"type":"text_delta","contentIndex":0,"delta":s}))
    }
    fn close(
        &mut self,
        log: &mut Journal,
        reason: &str,
        call: Option<Value>,
        error: Option<String>,
    ) -> Result<Value> {
        self.start(log)?;
        let mut m = self.reply.take().unwrap();
        m["stopReason"] = json!(reason);
        m["usage"] = self.response_usage.clone();
        let mut parts = vec![];
        if !self.text.is_empty() {
            self.update(json!({"type":"text_end","contentIndex":0,"content":self.text}))?;
            parts.push(json!({"type":"text","text":std::mem::take(&mut self.text)}));
        }
        if let Some(c) = call {
            parts.push(c);
        }
        m["content"] = Value::Array(parts);
        if let Some(s) = error {
            m["errorMessage"] = Value::String(s);
        }
        self.message(log, m.clone())?;
        // Several tool calls may belong to a single response. Charge it exactly once.
        self.response_usage = usage(&Value::Null, &Value::Null);
        Ok(m)
    }
    fn tool_start(&mut self, log: &mut Journal, name: &str, meta: &Value) -> Result<()> {
        let id = format!("fh_{}", &Uuid::new_v4().simple().to_string()[..16]);
        let label = format!(
            "freehand_{}",
            name.chars()
                .take(80)
                .map(|c| if c.is_ascii_alphanumeric() || c == '-' {
                    c
                } else {
                    '_'
                })
                .collect::<String>()
        );
        let mut args = json!({});
        if let Some(s) = meta["description"].as_str().filter(|x| !x.is_empty()) {
            args["description"] = json!(s.chars().take(240).collect::<String>());
        }
        let assistant = self.close(
            log,
            "toolUse",
            Some(json!({"type":"toolCall","id":id,"name":label,"arguments":args})),
            None,
        )?;
        emit(json!({"type":"tool_execution_start","toolCallId":id,"toolName":label,"args":args}))?;
        self.tools.push(Tool {
            id,
            name: name.into(),
            label,
            start: now(),
            assistant,
        });
        Ok(())
    }
    fn tool_end(
        &mut self,
        log: &mut Journal,
        name: &str,
        raw: &str,
        interrupted: bool,
    ) -> Result<()> {
        let Some(i) = self.tools.iter().position(|t| t.name == name) else {
            return Ok(());
        };
        let t = self.tools.remove(i);
        let (bad, status) = tool_status(name, raw, interrupted);
        let content = json!([{"type":"text","text":format!("Freehand · {status}")}]);
        emit(
            json!({"type":"tool_execution_end","toolCallId":t.id,"toolName":t.label,"durationMs":(now()-t.start).max(0),"result":{"content":content},"isError":bad}),
        )?;
        let m = json!({"role":"toolResult","toolCallId":t.id,"toolName":t.label,"content":content,"isError":bad,"timestamp":now()});
        emit(json!({"type":"message_start","message":m}))?;
        self.message(log, m.clone())?;
        emit(json!({"type":"turn_end","message":t.assistant,"toolResults":[m]}))?;
        emit(json!({"type":"turn_start"}))
    }
    pub fn event(
        &mut self,
        log: &mut Journal,
        pending: &mut VecDeque<Input>,
        e: Value,
    ) -> Result<()> {
        // Extensions can clear a status from session_shutdown after the result. UI frames
        // are out-of-band, never completion, content, or permission to start a new turn.
        if e["type"] == "plugin_ui" {
            let mut data = e["data"].clone();
            ensure!(
                matches!(data["method"].as_str(), Some("notify" | "setStatus")),
                "Invalid extension UI method"
            );
            data["type"] = json!("extension_ui_request");
            return emit(data);
        }
        ensure!(self.result.is_none(), "Unexpected event after result");
        let kind = e["type"].as_str().context("Invalid runtime event")?;
        ensure!(
            self.seen || kind == "session" || (kind == "result" && e["status"] == "error"),
            "MISSING_HEADER"
        );
        match kind {
            "session" => {
                ensure!(
                    e["schema"].as_u64() == Some(1),
                    "UNSUPPORTED_SCHEMA: not replaying this task"
                );
                ensure!(
                    !self.seen && e["resumed"].as_bool() == Some(log.sid.is_some()),
                    "Invalid session handshake"
                );
                let sid = e["id"].as_str().context("Missing Freehand session ID")?;
                if let Some(old) = &log.sid {
                    ensure!(old == sid, "Runtime changed session ID");
                } else {
                    log.bind(sid, json!({}))?;
                }
                self.seen = true;
            }
            "request_usage" => {
                self.response_usage = usage(&e["usage"], &Value::Null);
                if let Some(n) = e["contextTokens"].as_u64().filter(|n| *n > 0) {
                    log.context_tokens = Some(n);
                }
            }
            "text" => self.delta(log, e["delta"].as_str().context("Missing text delta")?)?,
            "tool_start" => self.tool_start(
                log,
                e["name"].as_str().context("Missing tool name")?,
                &e["args"],
            )?,
            "tool_end" => self.tool_end(
                log,
                e["name"].as_str().context("Missing tool name")?,
                e["result"].as_str().unwrap_or_default(),
                false,
            )?,
            "delivered" => {
                let i = pending
                    .iter()
                    .position(|p| p.inflight && e["ticket"] == p.ticket)
                    .context("Unexpected delivery ticket")?;
                self.user(log, &pending.remove(i).unwrap())?;
            }
            "rollback" => {
                let report = json!({"restored":e["restored"],"conflicts":e["conflicts"]});
                log.add(
                    json!({"type":"custom","customType":"freehand.orca.v1.rollback","data":report}),
                )?;
                self.rollback = Some(report);
            }
            "result" => {
                ensure!(
                    e["status"].is_string() && (e["summary"].is_null() || e["summary"].is_string()),
                    "Invalid result"
                );
                if self.seen && !e["usage"].is_null() {
                    let counters = &e["usage"];
                    ensure!(
                        counters
                            .as_object()
                            .is_some_and(|m| m.values().all(|v| v.is_number() || v.is_null())),
                        "Invalid usage"
                    );
                    // Only old workers with exactly one confirmed call can use a delta.
                    // Native results always include last_context_tokens (null if unknown).
                    if let Some(n) = counters["last_context_tokens"].as_u64().filter(|n| *n > 0) {
                        log.context_tokens = Some(n);
                    } else if counters.get("last_context_tokens").is_none()
                        && single_request(counters, &log.counters)
                    {
                        self.response_usage = usage(counters, &log.counters);
                        let n = self.response_usage["input"].as_u64().unwrap_or(0)
                            + self.response_usage["cacheRead"].as_u64().unwrap_or(0)
                            + self.response_usage["cacheWrite"].as_u64().unwrap_or(0);
                        if n > 0 {
                            log.context_tokens = Some(n);
                        }
                    }
                    let id = log.sid.clone().context("Missing active session")?;
                    log.bind(&id, counters.clone())?;
                }
                if let Some(ids) = e["unusedTickets"].as_array() {
                    for ticket in ids {
                        let p = pending
                            .iter_mut()
                            .find(|p| p.inflight && ticket == &p.ticket)
                            .context("Bad unused ticket")?;
                        p.inflight = false;
                        p.steer = false;
                    }
                }
                self.result = Some(e);
            }
            _ => {} // No internal reasoning, provider retries or raw commands on Pi stdout.
        }
        Ok(())
    }
    pub fn finish(
        mut self,
        log: &mut Journal,
        cancelled: bool,
        problem: Option<String>,
    ) -> Result<&'static str> {
        while let Some(t) = self.tools.first() {
            self.tool_end(log, &t.name.clone(), "", true)?;
        }
        let result = self.result.take().unwrap_or_default();
        let summary = result["summary"].as_str().unwrap_or("");
        let (reason, error) = if cancelled || result["status"] == "interrupted" {
            let detail = match &self.rollback {
                None => "No rollback confirmation. Inspect the working directory.".into(),
                Some(r) => format!(
                    "Restored: {}. Conflicts kept: {}. Untracked writes are preserved.",
                    r["restored"], r["conflicts"]
                ),
            };
            let s = format!("Freehand stopped. {detail}");
            self.delta(log, &format!("\n{s}"))?;
            ("aborted", Some(s))
        } else if problem.is_some()
            || !self.seen
            || !matches!(result["status"].as_str(), Some("done" | "replied"))
        {
            let msg = problem.unwrap_or_else(|| {
                if summary.is_empty() {
                    "Incomplete Freehand response".into()
                } else {
                    summary.chars().take(700).collect()
                }
            });
            ("error", Some(msg))
        } else {
            if !summary.is_empty() && !self.text.trim_end().ends_with(summary.trim_end()) {
                if let Some(tail) = summary.strip_prefix(&self.text) {
                    self.delta(log, tail)?;
                } else {
                    self.delta(log, &format!("\n\n{summary}"))?;
                }
            }
            ("stop", None)
        };
        let m = self.close(log, reason, None, error)?;
        emit(json!({"type":"turn_end","message":m,"toolResults":[]}))?;
        emit(json!({"type":"agent_end","messages":self.messages,"willRetry":false}))?;
        Ok(reason)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn sanitized_tool_results() {
        for (raw, expected) in [
            (
                "PRIVATE: Permission denied\n[exit 1, 0.2s]",
                "Exit 1 · 访问被拒绝",
            ),
            (
                "PRIVATE: command not found\n[exit 127, 0.2s]",
                "Exit 127 · 找不到命令",
            ),
            ("PRIVATE\n[exit 1, 0.1s]", "Exit 1"),
            (
                "[exit 0, 0.0s]\n[killed after 5s timeout]",
                "命令超时，已停止",
            ),
            (
                "bash: missing argument; nothing was run. Received: PRIVATE",
                "命令参数无效，未执行",
            ),
        ] {
            assert_eq!(tool_status("bash", raw, false), (true, expected.into()));
        }
        assert_eq!(
            tool_status("bash", "[exit 9, 0.1s]\n[exit 0, 0.1s]", false),
            (false, "Exit 0".into())
        );
        assert!(tool_status("bash", "[exit 0]", true).0);
        assert!(
            tool_status(
                "orca_write_file",
                "orca_write_file: operation failed (ValueError)",
                false
            )
            .0
        );
        assert!(!tool_status("mcp_tool", "[exit 1, 0.1s]", false).0);
    }
    #[test]
    fn strict_images() {
        assert!(
            images(&json!([{"type":"image","mimeType":"image/jpeg","data":"R0lGODlhOw=="}]))
                .is_err()
        );
        assert!(
            images(&json!([{"type":"image","mimeType":"image/gif","data":"R0lGODlhOw=="}])).is_ok()
        );
        assert!(images(&json!(vec![0; 9])).is_err());
    }
}
