# FreehandOrca 固定入口 · Windows x64

Orca 设置里的 Pi 命令只指向 `%LOCALAPPDATA%\Programs\FreehandOrca\FreehandOrca.exe`。这是一个 Rust 启动器；它从自身目录读取 `active.json`，将参数、工作目录和标准流交给 `versions\<版本>\FreehandOrca.exe`。不从工作目录或 PATH 选择桥接程序。不启动常驻服务，不主动下载更新。

## 使用与回退（PowerShell）

```powershell
$fh = "$env:LOCALAPPDATA\Programs\FreehandOrca\FreehandOrca.exe"
& $fh versions                 # 当前版、上一个版本、已安装列表及启动器版本
& $fh --version                # 实际选中的桥接版本
& $fh --doctor --check-orca --json
& $fh verify                   # 逐文件校验当前版本，再做离线启动测试
& $fh session-paths            # 列出日志与原生 transcript.json 的对应关系，不输出消息正文
```

切换不改 Orca 设置。**已经启动的进程继续运行原版本**，新建一个 Pi Chat 验证新版本。已有聊天重新启动 RPC 后也会跟随当前版本。`rollback` 是切换回上一个版本，不会撤销聊天、工具执行或项目代码；连续执行两次会再次切回。

```powershell
& $fh rollback                 # 回到上次激活的版本
& $fh use v1.5.0               # 或直接指定 Python 稳定版
& $fh use v2.0.0-alpha.4       # 再次使用 Rust 试验版
```

## 本地安装和激活

仅安装自己构建或已核实来源的 Windows x64 发行目录。`release.json` 是文件完整性清单，不是发布者签名；**导入和验证都会运行包里的程序**。不能拿单个 Rust EXE 或任意源码目录当作发行包。旧的 v1 单文件 `--deploy-to` 等命令不要用在固定入口上。

```powershell
$package = (Resolve-Path .\dist\v2.0.0-alpha.4).Path
& $fh install $package         # 校验并注册，不改变当前版
& $fh deploy $package          # 一步安装并激活
& $fh verify v1.5.0
```

- 新包先在同盘临时目录复制并逐文件校验；启动测试检查版本号、离线模型发现，以及 Rust 的 Python 适配器能否启动。整个目录发布后才原子更新 `active.json`。同一版本禁止静默覆盖，内容变更需新的版本号。`deploy.lock` 只在操作期间上锁。
- 切换/回退重新校验目标及试启动，失败不提交新状态。进程启动时检查登记的清单和可执行入口。运行中的任务报错**不会**自动重试、自动重发或换版本继续执行。必要时手动 `rollback`。
- 稳定版和试验版共享 Freehand 设置及对话。不要同时打开同一个会话，不要在旧进程尚存时删除旧版本目录。

## 会话在哪里

默认根目录是 `%USERPROFILE%\.freehand`，若启动时指定 `FREEHAND_HOME` 则以该值为准。

- `orca-bridge\sessions\<时间戳>_<桥接会话 UUID>.jsonl`：Pi RPC 视图、工具状态、续聊映射。同名 `.lock` 为写入锁，不是聊天记录。
- 对应的 `sessions\<Freehand ID>\transcript.json`：Freehand 原生上下文。同目录还有 `session.json`、`config.json` 等。`session-paths --json` 按日志最近写入排序，读取 `customType=freehand.orca.v1` 的 `data.id`；没有发出首轮时 ID 可为空。Orca 自己的 Chat ID 不是这个 ID。
- 备份时应等会话空闲，再一起保留桥接日志和对应的完整原生目录。不要直接编辑正在写入的日志，也不要公开上传其中的消息、路径或工具输出。

## 构建及 v1.5.0 首次迁移

需 Windows x64、Rust 工具链和 Python 3.12。用 `build_rust.py` 生成的目录含新的多文件 `release.json`；早期不含清单的单独 ZIP 不能直接 `deploy`。`build_launcher.py` 使用已有的两个发布目录构建可移动的管理包，本身不安装或改 Orca 设置。可在独立目录运行管理包，也能将 Orca 的 Pi 命令指向管理包入口。

```powershell
python -I -B build_launcher.py dist\managed-v1 --stable dist\v1.5.0 --candidate dist\v2.0.0-alpha.4
python -I -B tests\manager_windows.py dist\managed-v1
python -I -B tests\migration_windows.py dist\managed-v1
python -I -B tests\orca_smoke.py dist\managed-v1\FreehandOrca.exe
```

只对本机**已由旧安装器管理的 v1.5.0** 首次安装时使用以下操作。之后用 `deploy` / `use` / `rollback` 即可，不要重复迁移。

```powershell
python -I -B migrate_launcher.py dist\managed-v1                          # 只读检查
python -I -B migrate_launcher.py dist\managed-v1 --apply --timeout 7200   # 显式授权后执行
```

默认等待所有本地 Orca 任务。若只需等待使用桥接器的 Pi / Freehand，在命令末尾加 `--bridge-only`，此时其他 Agent 的任务不会阻止迁移，仍核对实际执行进程。

一次性迁移在本地检查 Orca 和 Freehand 进程，连续空闲 20 秒才替换入口；状态未知、等待超时或切换前新任务介入时不改入口。保留 `.fh-versions` 的旧备份和仍在使用的旧进程镜像。安装后检查真实 Orca 模型探测；若检查失败，通过新入口切回 v1.5.0。迁移不修改 Orca 数据库、工作区或原生会话。
