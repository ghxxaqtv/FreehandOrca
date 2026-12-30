# Rust 试验版 · 2.0.0-alpha.2

> **多账号派单**：[独立登录、按模型选择账号和历史会话位置](accounts.md)。`desktop` 跟随桌面登录；命名账号独立绑定。

`rust-rewrite` 从 `v1.5.0` 分出，保留原 Python 实现和发行工具。直接构建不会改正式安装。已使用[固定入口](launcher.md)时，无需更改 Pi 配置，首次需通过 `install` 注册完整发行目录，注册后才可用 `use v2.0.0-alpha.2` 切换。 这是 Windows x64 多文件试验包，不能单独分发 EXE。不要用 v1 的单文件部署器安装它。

## 本机试用

```powershell
cd .\FreehandOrca
$exe = (Resolve-Path .\dist\v2.0.0-alpha.2\FreehandOrca.exe).Path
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
- 当前只支持已验证的 Freehand 原生布局。版本不兼容时拒绝提交，不切换到功能较少的 CLI。已有 `--doctor`、`--orca-trust`、`--check-project`、审批和诊断接口；不提供 `--deploy-to`、`--rollback-at`、`--status-at` 或 `--set-freehand`。`--doctor` 中 `bridge` 是 Rust 版本，`adapter` 是复用库的版本。仍借用 Orca 的 Pi Chat 身份。

## 构建与验收

开发机：Windows x64、Python 3.12、Cargo、Rust stable、对应的 Windows 链接工具。`rust/Cargo.lock` 锁定 Rust 依赖。PyInstaller 仅用于打包 Python 运行时，使用者无需独立安装 Python。本机使用 `x86_64-pc-windows-gnu`，GNU 的 `dlltool.exe` 与 `as.exe` 需位于同一目录，可用 `RUSTFLAGS=-C dlltool=<toolchain>/dlltool.exe` 指定。现有本机 Git Bash 可先 `source build/rust-env/env.sh` 载入项目内工具链；此目录仅在本机存在，不随 Git 分发。没有更改系统 PATH。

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
```

输出目录必须不存在。`rust_offline.py` 会在系统临时目录为测试单独构建模拟 IPC 进程，生产包没有替换工作进程的测试参数。`test_host.py` 依赖本地 Freehand 以及部分测试所用的 Git、Node 和 Pi 扩展加载器。可额外运行以下命令；第一条是 Python 参考实现回归，不要将它等同于 Rust 测试数量。

```powershell
python -I -B -m unittest discover -s tests -v
$old = (Resolve-Path .\dist\v1.5.0\FreehandOrca.exe).Path
python -I -B tests\rust_interop.py $old $exe
python -I -B tests\bench_discovery.py $old $exe --samples 7
```

性能测试用相同临时配置、各一次预热、交替执行，计时从创建进程到收到第一行完整模型列表，不含进程退出、登录、实际模型请求或生成时间。不要将这项差异当作整轮聊天加速比。
