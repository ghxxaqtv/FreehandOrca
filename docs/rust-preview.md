# Rust 试验版 · 2.0.0-alpha.5

> **多账号派单**：[独立登录、按模型选择账号和历史会话位置](accounts.md)。`desktop` 跟随桌面登录；命名账号独立绑定。

`rust-rewrite` 从 `v1.5.0` 分出，保留原 Python 实现和发行工具。直接构建不会改正式安装。已使用[固定入口](launcher.md)时，无需更改 Pi 配置，首次需通过 `install` 注册完整发行目录，注册后才可用 `use v2.0.0-alpha.5` 切换。 这是 Windows x64 多文件试验包，不能单独分发 EXE。不要用 v1 的单文件部署器安装它。

## 上下文与累计用量（alpha.5 起）

- Orca 的上下文条表示最近一次正常模型请求的输入占用，不是整轮任务的累计账单。`get_session_stats.contextUsage` 单独上报 `tokens`、`contextWindow` 和百分比；`tokens.total` 仍累计整个会话的输入与输出，允许超过窗口。用量由运行时提供，工具运行期间不按字符数预测下一次请求。
- 每次模型响应分别生成 Pi `usage`，输入中的缓存读取、写入只各算一次。一个响应触发多个工具时只给第一条消息记量；内部压缩、保活不作为普通助手消息显示。下一次模型请求可以比上一次小，不固定在历史峰值，也不截断到 100%。
- 恢复旧聊天时从已校验会话的本地元数据读取最后的上下文数字；回放时在内存中忽略旧版把多次调用合并在最后消息上的用量，不重写日志。无法确定占用时可返回未知值，不以累计账单代替。Orca 自身缓存的旧显示可能需重启对应 RPC 或收到新响应才能更新。

## 自定义安装位置（alpha.4）

默认检查 `%LOCALAPPDATA%\Programs\Freehand\resources\freehand\freehand.exe`。`--locate` 只列候选。自定义位置用 `& $exe --set-freehand $cli --json` 固定已核实的官方 CLI 绝对路径（不是桌面 EXE）；会启动该文件检查版本和命令行参数，验证原生布局后才写入当前 Freehand 主目录的 `orca-bridge/cli.json`。仅改变该目录内桥接器的选择，不修改 Freehand 安装文件。测试非默认安装时另设 `$env:BRIDGE_TEST_FREEHAND = $cli`，用于临时测试目录。

## 任务进度与工具描述（alpha.3 起）

- 桥接聊天默认使用 Freehand 0.2.1 原生的 `progress_updates`，包括首个工具前的简短说明、重要发现或阻塞时的汇报，以及长时间沉默时的提醒。只在本轮工作进程中生效，不写入全局设置、会话配置或 `prompt.md`。会话显式设为 `false` 时尊重关闭；未设置时使用主配置中的偏好，缺省为开。重启到新版本的 RPC 后，未设置该选项的旧会话也可生效。
- 连续 5 个无可见文字的模型回复，或至少 1 个无文字回复且计时达到 60 秒，才会在下一次正常模型请求中附上提醒。连续沉默最多提示 3 次，收到公开文字后重新计数。它不是定时器，不会在长命令还没结束时凭空生成汇报，也不保证模型每分钟发言；提示和回复本身仍会使用少量 token。
- 只引入原生工具的交互式 `description` 要求，保留无界面执行，不启用终端提问。桥接器按模型给出的简短说明展示 Bash 操作，未提供说明时使用通用标签。公开回复随工具调用一起返回时也会转发，已流出的文字不重复；不转发内部推理。命令结果只展示状态、退出码及可识别的固定类别（如权限、路径、超时），不回显完整命令和原始输出。`Exit 1` 不必然表示整个任务失败。
- `tests/orca_smoke.py` 在放行最终答复前检查 `orca agent read` 已有两条进度、会话仍是 `working`、测试命令标为失败，再检查最终答复。该 CLI 的工具字段只含名称和状态，描述与退出码另在 Pi RPC 和会话记录中验证。测试只用隔离配置、本地模拟模型和测试目录。

## 本机试用

```powershell
# 从仓库根目录执行
$exe = (Resolve-Path .\dist\v2.0.0-alpha.5\FreehandOrca.exe).Path
& $exe --version
& $exe --doctor --json
& $exe --orca-trust --json
'{"type":"get_available_models","id":1}' | & $exe --mode rpc --no-tools --no-session --no-mcp
```

以上操作不发模型请求。`--doctor --check-orca` 看到的是桌面 Orca 现有的 Pi 命令配置，不能代替新包验收。要用独立的临时 Orca 主机验证，运行 `python -I -B tests\orca_smoke.py $exe`。它只通过回环地址使用模拟模型，真实调用本机的 Orca、Freehand 和工具，创建并清理临时测试文件。

若不使用固定入口而想手动试用，记下原来的 Pi 命令，在 Orca 设置 → 智能体 → Pi → 命令填入 `$exe` 对应的完整路径，保存后新开 Chat。保留同级 `FreehandRuntime` 子目录，再切回原路径即可恢复稳定版。两个版本共享 Freehand 的项目设置、授权和对话目录，**不要同时写同一个会话**。日常工作优先用稳定版；建议先用无重要文件的新目录测试。

## 分工与限制

- `rust/src/main.rs`：Pi RPC、模型发现、异步消息循环和队列；`journal.rs`：兼容 v1 的 JSONL、前序 ID 校验、目录与会话锁、用量；`events.rs`：流式回复、附件校验、工具状态和取消报告；`worker.rs`：本机进程、分叉与管道。模型发现、版本查询和读取本地聊天记录不启动 Python。
- `rust/adapter.py` 是每轮独立的 Python 适配器。Rust 只从主程序旁的 `FreehandRuntime` 启动它，不从工作目录和系统 PATH 搜索。IPC v1 在预检通过后才传递用户消息，不回灌整份 Pi 历史。原生 Freehand 0.2.1 负责实际推理和工具；`fhbridge` 的信任、同仓分叉校验、受管编辑回滚、扩展与 MCP 授权在两个版本间复用。Node.js 和 Pi 扩展加载器只有扩展需要；不运行 Pi 模型循环。
- 插话用当前 Python 工作者即时复核授权；读到 `delivered` 后才记为送达。未发送的消息或运行时明确交回的待处理消息可转入下一轮；未知投递状态不会自动重发。模型结果之后只接收扩展的 `notify` 和 `setStatus` 通知，不接受第二份结果。取消不会强行还原 shell、外部工具或有冲突的改动。
- 当前只支持已验证的 Freehand 原生布局。版本不兼容时拒绝提交，不切换到功能较少的 CLI。已有 `--doctor`、`--orca-trust`、`--check-project`、审批和诊断接口；不提供 `--deploy-to`、`--rollback-at`、`--status-at`。`--doctor` 中 `bridge` 是 Rust 版本，`adapter` 是复用库的版本。仍借用 Orca 的 Pi Chat 身份。

## 构建与验收

开发机：Windows x64、Python 3.12、Cargo、Rust stable、对应的 Windows 链接工具。`rust/Cargo.lock` 锁定 Rust 依赖。PyInstaller 仅用于打包 Python 运行时，使用者无需独立安装 Python。本机使用 `x86_64-pc-windows-gnu`，GNU 的 `dlltool.exe` 与 `as.exe` 需位于同一目录，可用 `RUSTFLAGS=-C dlltool=<toolchain>/dlltool.exe` 指定。也可使用 MSVC 工具链与相应的 Windows SDK。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
cargo fmt --manifest-path rust/Cargo.toml --check
cargo test --locked --manifest-path rust/Cargo.toml
cargo clippy --locked --manifest-path rust/Cargo.toml --all-targets -- -D warnings
.\.venv\Scripts\python.exe -I -B build_rust.py dist\rust-candidate
$exe = (Resolve-Path .\dist\rust-candidate\FreehandOrca.exe).Path
.\.venv\Scripts\python.exe -I -B tests\rust_offline.py $exe
$env:BRIDGE_TEST_EXE = $exe
python -I -B -m unittest discover -s tests -p test_host.py -v
Remove-Item Env:BRIDGE_TEST_EXE
python -I -B tests\orca_smoke.py $exe
.\.venv\Scripts\python.exe -I -B tests\clients_accounts.py $exe --orca
```

输出目录必须不存在。`rust_offline.py` 会在系统临时目录为测试单独构建模拟 IPC 进程，生产包没有替换工作进程的测试参数。`test_host.py` 依赖本地 Freehand 以及部分测试所用的 Git、Node 和 Pi 扩展加载器。可额外运行以下命令；第一条是 Python 参考实现回归，不要将它等同于 Rust 测试数量。

```powershell
python -I -B -m unittest discover -s tests -v
$old = (Resolve-Path .\dist\v1.5.0\FreehandOrca.exe).Path
python -I -B tests\rust_interop.py $old $exe
python -I -B tests\bench_discovery.py $old $exe --samples 7
```

性能测试用相同临时配置、各一次预热、交替执行，计时从创建进程到收到第一行完整模型列表，不含进程退出、登录、实际模型请求或生成时间。不要将这项差异当作整轮聊天加速比。
