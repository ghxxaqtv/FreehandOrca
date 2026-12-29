# 扩展、MCP 与数据边界

## 自动信任 Orca 项目

v1.5.0 在每次发起桥接请求、分叉和原生工作进程启动时核对当前配置。不扫描磁盘上的其他仓库，不安装后台任务，不写 Orca 或 Freehand 的信任库。`--orca-trust --json` 是只读清单，包含项目路径，不在诊断日志中记录这些路径。

```powershell
$exe = "$env:LOCALAPPDATA\Programs\FreehandOrca\FreehandOrca.exe"
& $exe --orca-trust --json
& $exe --check-project 'D:\path\to\checkout' --json
```

- `orca-project`：本机当前 Orca 配置下的项目。自动信任开关必须明确开启。只允许路径规范的本地固定盘目录。排除远端主机、网络共享、已隐藏项目、单独要求询问的项目、重复或格式不明记录；普通文件夹不向未登记的子目录、父目录或嵌套仓库传递权限。
- `orca-worktree`：实际 Git 登记的同一仓库工作树。核对 Git 公共目录、登记列表和工作树元数据的反向链接。目标在 Freehand 中标记为 `untrusted` 时始终阻止继承。若来源被明确拒绝，也不能作为授权来源。
- `trusted` / `inherited`：来自 Freehand 既有手动信任，不由 Orca 删除。`projectInstructions` 是最终结果。关闭 Orca 的自动信任或设为「让 Agent 询问」只停用来自 Orca 的自动授权；要禁止独立手动授权，需要另在 Freehand 撤销。
- 新增项目可在下一次发送时加载上下文。移除或隐藏项目后，后续请求重新检查；若旧会话已载入被撤销的指令，返回 `TRUST_REVOKED`，用新聊天继续。已发送的输入、旧记录或已运行的命令不会倒退。会话文件 `orca-context.json` 只标记需要复核，不授予权限。代码执行扩展和 Pi MCP 的额外许可仍是必要的，项目登记不替代这些授权。
- `--doctor --json` 的 `orcaProjectTrust` 为 `enabled`、`disabled` 或 `unavailable`。Orca 1.4.324 CLI 的项目清单不返回全局开关，因此从 `%APPDATA%\Orca`（或 `ORCA_USER_DATA_PATH`）按配置索引定位当前本地 profile，以 SQLite `mode=ro` 单次读取当前开关与项目行。缺失、数据库不可读、切换中或结构不兼容则不自动授权，不沿用旧缓存。更新 Orca 后可运行 `--orca-trust` 和 `tests/orca_smoke.py` 复核。

## 入口授权

以下命令针对选定的 `$env:FREEHAND_HOME`，未设时为 `$HOME\.freehand`。以实际路径和名字替换示例。**授权就是允许本机代码执行**，仅审查后使用。桥接层不为扩展或 MCP 提供额外沙箱，子进程使用当前 Windows 用户权限。

```powershell
$exe = (Resolve-Path .\dist\v1.5.0\FreehandOrca.exe).Path
& $exe --approvals --json
& $exe --approve-extension 'D:\trusted\my-extension.ts' --json
& $exe --approve-mcp "$HOME\.pi\agent\mcp.json" --server docs --json
& $exe --revoke 'D:\trusted\my-extension.ts' --json
& $exe --revoke "$HOME\.pi\agent\mcp.json" --server docs --json
```

- 授权没被写入项目。`orca-bridge/approvals.json` 只含路径、条目名和摘要，不复制 MCP 密钥。扩展绑定到规范路径及入口文件内容；MCP 绑定到配置文件路径、服务名和配置内容。入口文件或配置改变需要重新授权。执行插件可能动态导入其他模块；未固定其所有依赖或远端内容。不要把授权当作依赖审计或代码签名。
- 已核验内置项是 Orca 1.4.324 默认配置目录的 `orca-background-compaction.ts`、`orca-background-work.ts`。在自定义配置目录或脚本升级后需要核验或显式授权。`--no-extensions` 不加载扩展。没有自动扫入 Pi 第三方包、密钥库或 Pi Harness。
- 使用 Pi 1.10.0 安装的扩展加载器和 Node.js。支持 `session_start`、`before_agent_start` 追加提示、`agent_start/end`、`tool_call`、`tool_result`、`session_shutdown`、工具注册和基本通知/状态。宿主每轮独立，Freehand 管理会话和压缩。不是完整 Pi SDK；不接管 Pi provider、TUI、所有 UI 交互、自动后台压缩、Pi 斜杠命令或跨轮 JS 内存。未实现 API 报错时不得假定扩展已生效。
- Pi MCP 配置使用 `mcpServers`。支持绝对可执行文件路径的 stdio 和 Freehand MCP 客户端支持的 URL 传输，`--no-mcp` 禁用。跳过隐藏项，不支持 Pi 专属 OAuth、工具搜索器和部分扩展专用配置。工具名映射为 `mcp__服务名__工具名`；过长或冲突将报错。原生 Freehand 的工具配置不由这份 Pi 授权表管理。
- Orca 正文、系统约束、技能、工具定义和相应结果会交给所选模型。获准的扩展也能看到当前输入和工具参数。Freehand 会话位于 `sessions/<id>`，Orca 展示记录另存于 `orca-bridge/sessions`；删除其中一份不是全量删除。`--diagnostics` 不等于会话记录，仅读取有限的诊断码。

## v1.4.0 应用方式

主进程提供 Pi JSONL RPC。每轮子进程从已选 Freehand 安装的 `_internal` 加载官方 `session`、`hooks`、`runtime.agent` 等模块。只在子进程内追加明确传入的约束与工具，不修改 Freehand 安装包。通过原生 `submit` 注入 `input_image`、`queue_message` 交付插话。工具适配器在模型返回调用后按内存句柄分派，额外工具不把参数拼入 shell，Pi 不执行第二轮模型调用。遇到不支持的 Freehand 版本，命令行仅能处理基本文本；请先自检，不要假定高级能力继续可用。
