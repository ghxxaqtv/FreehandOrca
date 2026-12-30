# FreehandOrca

> **多账号派单**：[独立登录、按模型选择账号和历史会话位置](docs/accounts.md)。`desktop` 跟随桌面登录；命名账号独立绑定。

> **已使用固定入口？** 请看[版本管理、部署、回退与会话存储](docs/launcher.md)。用 `versions` 查询、`rollback` 回退，勿再对固定入口使用旧的单文件安装命令。

> **`rust-rewrite` 试验分支**：请先看 [Rust 2.0.0-alpha.3 试用、构建与测试](docs/rust-preview.md)。alpha.3 恢复原生任务进度与工具说明。试验版是 Rust 主程序 + 同级 `FreehandRuntime` 子目录。以下 v1 的单文件安装指令不适用于试验版。

用 Orca 的 **Pi → 聊天（Chat）** 入口运行本机 Freehand。默认模型取自 Freehand 配置，不启动 Pi 的模型循环或 Pi 的系统提示生成器。Orca 的 Agent 名称仍是 Pi。

**已验证组合**：Windows 11 x64、Orca 1.4.324、Freehand 0.2.1、Pi 1.10.0 / Node 24。v1.4.0 使用已安装的 Freehand Python 运行时加载原生图片、工具调用、插话和项目上下文。不会修改或打包 Freehand 的源文件。只有加载获准的 Pi 扩展时才需要 Node 和 Pi 扩展加载器。不是安装到 Linux/远程主机即可使用的构建。

## 入口与发布（原 v1 单文件版）

源码仓库 `.` 和安装目录分离。`dist\v1.5.0` 是本机编译产物，Git 只保存源码。Git 提交、切换分支或重新构建不会改变 Orca 正在使用的版本。

```powershell
cd .\FreehandOrca
$exe = (Resolve-Path .\dist\v1.5.0\FreehandOrca.exe).Path
$dest = "$env:LOCALAPPDATA\Programs\FreehandOrca"
& $exe --doctor --check-orca --json
& $exe --orca-trust --json
& $exe --status-at $dest --json
& $exe --check-project '.' --json
```

`transport: native-freehand` 表示版本和本地运行时布局可识别。`orcaModelDiscovery` 仅检查**已配置的桌面入口**；它不是候选版本的完整验收。`limited-cli` 不能传图或主动插话，当需求依赖高级能力时会拒绝发送，不会静默忽略系统约束。已验证 Freehand 0.2.1 的内部接口并非公共稳定 API，升级前请跑集成测试。

```powershell
# 以下会修改安装目录；确认候选可信、关闭使用该入口的旧聊天后再执行。
& $exe --deploy-to $dest --json
& "$dest\FreehandOrca.exe" --version
# 如需回退，从仓库的发行目录运行，不要运行安装目录里的自身：
& $exe --rollback-at $dest --json
```

Orca 设置 → 智能体 → 已安装 → Pi → 命令：`%LOCALAPPDATA%\Programs\FreehandOrca\FreehandOrca.exe`。新开 Pi Chat 即可，别用 Pi 的 CLI 视图。若要改回原 Pi，清空命令后按 Tab 保存。**恢复原 Pi** 与**回退到旧版桥接**是两个不同的操作。不要交叉导入两者的历史。

## 给 Orca 派单者

- `--spec` 仍是任务正文。`--append-system-prompt` 加入 Freehand 的系统层，接受文本或 UTF-8 文件；`--skill` 支持单个 Markdown、技能目录或含子技能的目录。不将 Pi 整套提示词或历史拼进每一轮。关键验收标准宜直接写入任务正文，受限、缺失或超出预算的显式上下文会报错。
- **v1.5.0 自动信任**：在当前本机 Orca 配置中打开「启动智能体时自动信任文件夹」，已登记且未单独设为「让 Agent 询问」的 Git 项目和普通文件夹就能读取 `AGENTS.md` 与本地技能，无需再逐一到 Freehand 中确认。可信来源的 Git 子工作树需同时满足同仓和实际登记关系，普通文件夹仅限目录本身，明确拒绝优先。`--no-context-files` 禁用项目上下文。
- 信任只在桥接器内动态判断，不写入 Freehand 全局项目列表，不开启独立 Freehand 的会话权限。新添加项目在下一轮识别，移除、隐藏或关闭授权后，已载入指令的旧聊天会被拦截，请另开聊天。正在执行的任务不会因此被强行停止。**原有 Freehand 手动授权与 Orca 独立**。`--orca-trust --json` 查看本机项目列表，`--check-project <绝对路径> --json` 查看工作树的最终判断。详情见 [信任规则](docs/integrations.md#自动信任-orca-项目)。
- `prompt.images`：PNG / JPEG / WebP / GIF，每条最多 8 张、解码后合计 16 MiB；最终还受提供方、模型和 Orca 限制。支持图片单发。图片数据会保存在本地会话中。
- 运行中用 `orca agent send <会话> '补充要求' --now --json` 发插话，对应 Pi `steer`。Freehand 能在流中接收时立即交付，否则在下一安全边界处理；尚未交付的消息转到下轮。`--after` / `follow_up` 等待当前轮完成。队列上限 16 条；取消清空等待项；错误不自动重试。并非每个模型都能在生成中的同一 token 处打断。
- `--fork <桥接会话 JSONL 绝对路径>` 创建独立会话，不是把 `--session` 指向别的目录。可在同目录或受信任的同仓登记工作树之间分叉；只复制已完成的用户/助手文字和新的工作目录上下文，不复制图片、工具输出、设置、旧系统指令或凭证。原对话正文若含敏感信息仍随文字带入。超大历史拒绝而不截断。分叉后父子各自续聊。
- 取消时，`orca_write_file` 写入的 UTF-8 普通文本（单文件 ≤ 4 MiB）在身份和内容未变化时恢复本轮之前的字节，新增文件有条件删除。后改、替换、链接、冲突文件保留并报告；不做 `reset/checkout/clean`。shell 命令、扩展、MCP 直接写入、外部系统及异常断电没有可靠归属，不自动撤销。未收到回滚确认时先检查工作树。存在冲突可查看 Freehand 会话的 `orca-turns/<id>/edits.json`，其中可能有旧文件内容，勿对外分享。

## 扩展与 MCP

仅允许与本机核验值及位置均匹配的 Orca 内置脚本，或明确批准的扩展入口。未知显式扩展拒绝启动。Pi 的 `~/.pi/agent/mcp.json` 或可信工作树的 `.pi/mcp.json` 中的服务须逐项批准；未批准或配置变化的项不启动并提示。授权具体操作、能力边界见 [集成说明](docs/integrations.md)。

## 测试和构建

在 Windows x64、Python 3.12 的 PowerShell 执行，构建输出目录必须不存在：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe -I -B -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -I -B build_windows.py dist/candidate
$env:BRIDGE_TEST_EXE = (Resolve-Path .\dist\candidate\FreehandOrca.exe).Path
python -I -B -m unittest discover -s tests -p test_host.py -v
python -I -B tests/orca_smoke.py $env:BRIDGE_TEST_EXE
Remove-Item Env:BRIDGE_TEST_EXE
```

`test_host.py` 用已安装的 Freehand 与回环模拟端点，不发真实模型请求。`orca_smoke.py` 显式启动临时本机 Orca 主机、禁用配对、使用独立配置和临时目录，并只结束该测试服务。不要将测试结果理解为所有远程提供方均已实测。`release.json` 检验文件一致性，不代替发布者签名。

[自检、升级和回退](docs/compatibility.md) · [扩展与数据边界](docs/integrations.md) · [独立 Agent 调研](docs/native-agent.md)
