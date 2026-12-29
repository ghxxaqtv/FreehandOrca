# Freehand 直连 Orca 的 Pi Chat

本机验证环境：Windows 11、Orca 1.4.324、Freehand 0.2.1、Python 3.12。**只借用 Pi 的 JSONL RPC 协议，不运行 Pi 本体。**

## 构建单文件版本（v1.1.0 起）

开发机要求 Windows x64 和 Python 3.12；发行版无需安装 Python、Pi SDK 或 .NET 编译器。请在仓库目录用 PowerShell 运行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe -I -B -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -I -B build_windows.py dist/candidate
```

请使用不存在的输出目录。构建先以没有 Python 的 PATH 和临时 Freehand 配置运行 `--version` 与无会话 RPC 探测，通过后才生成 `FreehandOrca.exe` 和 `release.json`。清单的 SHA-256 用于校验文件一致性，不是发布者签名。只运行自己构建或信任的版本。不会安装到本机，也不会改 Orca。

## 使用

在 Orca 新建聊天时选择 **Pi → 聊天 (Chat)**，确认模型名为 **Freehand · GPT-6.3-Astra**（ID `freehand/gpt-6.3-astra`）。不要用 CLI 视图或恢复旧 Pi 会话。已在运行的 Pi 进程不会热切换。全局默认 Agent 和外部终端 `pi` 不变。

- 本机命令：`%LOCALAPPDATA%\Programs\FreehandOrca\FreehandOrca.exe`。
- 旧版 v1.0.4 的适配器和 exe 同目录，使用本机的 Python 3.12 和 `%LOCALAPPDATA%\Programs\Freehand\resources\freehand\freehand.exe`。v1.1.0 起运行不再依赖 Python 安装路径。
- Freehand 自行登录、选择模型、加载项目规则与技能、压缩上下文及执行工具。适配器仅读取 Freehand 的本地配置和模型信息，不需要额外 API Key。更换模型后请新建聊天。
- 适配器只把当轮用户文本通过 stdin 传给 `freehand -p - --json`，续聊指定 `--resume` 完整 ID。不会调用 `pi`、导入 Pi SDK、加载 Pi 扩展、拼接历史或转发 Pi 系统提示。Orca 的 Pi 专属扩展、追加指令、Pi 权限钩子和 Pi MCP 不会转交给 Freehand。
- 仅用于允许 Freehand 自己执行命令和编辑文件的可信工作区。Freehand 无界面模式不提供逐项交互审批；未被 Freehand 信任的目录可能不加载当地 AGENTS.md 或技能。遇到 Orca 只读、禁用工具等受限请求，适配器拒绝执行。不要将它视作沙箱。
- 新聊天绑定独立 Freehand 会话。对话内容保存在 Orca、`%USERPROFILE%\.freehand\sessions` 和 `%USERPROFILE%\.freehand\orca-bridge\sessions`（自定义 `FREEHAND_HOME` 时对应移动）。后者是包含消息、用量和关联 ID 的展示记录，**不作为模型的输入**。删除其中一处不会自动清除其他地方。
- 支持文本流式回复、同一目录继续聊天、工具状态摘要、停止和推理强度；执行和原始工具结果留给 Freehand。暂不支持图片、Pi 插件与斜杠命令、Pi 手动压缩、跨目录 fork、运行中插话或导入旧 Pi 聊天。取消不回滚已写入的文件。

## 恢复原 Pi

在 **Orca 设置 → 智能体 → 已安装 → Pi → 命令** 清空自定义路径，按 Tab 保存（原来为默认值 `pi`）。然后新建 Pi Chat。用 `orca agent models --agent pi --json` 查看模型是否恢复。不要在仍需使用 Freehand Chat 历史时通过原 Pi 加载这些桥接会话。若要卸载，在恢复设置、结束适配器进程后再移除 `FreehandOrca` 安装目录。无需修改 PATH、原 Pi、Orca 安装包或数据库。

## 源码及测试

- `freehand_pi.py`：纯 Python 标准库实现的协议适配器。
- `build_windows.py`：使用固定版本的 PyInstaller 将标准库和适配器一并打包。
- `python -I -B tests/test_bridge.py -v`：使用离线模拟器，不需要登录或模型调用。`tests` 目录不参与正式运行。
- 实机端到端验证：独立 Orca host 创建 `structured` 原生聊天，第一轮记住测试标记，第二轮未重复标记，正确取回；两轮合计一个 Freehand 会话、两次模型请求、零工具调用。桌面端仅检查了实际配置与模型发现，没有额外发送测试消息。

## 仓库与安装目录

- 本机源码仓库：`.`。`v1.0.4` 是初次接入时的桥接版本，不是 Pi、Orca 或 Freehand 的版本号。
- Orca 调用 `%LOCALAPPDATA%\Programs\FreehandOrca\FreehandOrca.exe`，而非仓库里的开发副本。Git 提交、切换分支、打标签或重新构建均不会改变运行中的安装版本。发布时需要单独部署并验证。
- `dist` 只存本机构建产物，不纳入 Git。再次构建请提供一个新目录，例如 `python -I -B build_windows.py dist/candidate`。
- [更新后的兼容检查及自动维护方案](docs/compatibility.md)（设计说明，目前不含自动更新服务）。
