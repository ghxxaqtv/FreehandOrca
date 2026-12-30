# Native progress updates / Freehand 原生任务汇报

[Progress patch](https://github.com/ghxxaqtv/FreehandOrca/commit/5e081d92f8c3375efa0359346d7526b1a6785682) · [Adapter](../fhbridge/native.py) · [Pi events](../rust/src/events.rs) · [Runtime tests](../tests/test_host.py) · [Live Orca test](../tests/orca_smoke.py)

## Adapting the idea to an ACP client

This project speaks Pi RPC, **not ACP**. With Freehand 0.2.1, headless use can leave native progress disabled. First check whether the runtime produced a public message, then inspect server notifications and client rendering separately.

1. Enable `progress_updates` after loading runtime settings and before the native prompt is built. Honor an explicit opt-out on new and resumed chats. Do not enable interactive terminal input merely to get progress updates.
2. Request the native `description` field in the Bash tool schema. Use a short safe description for display, never the command line as a fallback.
3. Forward public text deltas and any missing suffix of the committed public reply **before** tool execution. A single response may contain both text and a tool call. Avoid duplicate text, internal traces and hidden reasoning.
4. For ACP, map public text to `session/update` → `agent_message_chunk`, and tool titles/status to `tool_call` / `tool_call_update` using the installed SDK. Keep the prompt active until the turn really ends. An intermediate message is not a completion signal.
5. Hold the mock model's final response. Verify that the client is still working and already shows intermediate messages. Then release the final response and verify exactly one copy of each message.

## 中文排查要点

先区分「运行时没有生成」「服务端没有转发」「客户端没有展示」。Freehand 0.2.1 无界面模式可能默认关闭原生进度提醒。当前实现不启动交互式终端，只在工作进程中覆盖进度开关并启用工具描述；公开文字优先流式发送，收到已确认的回复后只补发缺失后缀，不发送隐藏推理或完整命令。

原生提醒是下次正常请求的附加提示，不是每分钟强制发消息。不同版本要重新核实加载配置、生成提示和发出工具事件的时机。移植到 ACP 时使用其通知协议，不要照抄本仓库的 Pi 消息结构。验收时先阻塞最终答案，确保任务尚未结束就能看到进度，再检查解除阻塞后没有重复文字。
