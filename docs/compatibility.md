# 兼容性维护

## 自动检查（v1.2.0 起）

没有后台进程、计划任务或收费探测。首次允许发送的真实文本请求会在启动 Freehand 前，在已选的 CLI 目录运行 `--version`、`--help` 检查 `-p -`、`--json`、`--model`、`--effort` 和 `--resume`，并尝试读取本机 Orca 版本。缓存位置为 `$FREEHAND_HOME/orca-bridge/compatibility.json`（默认主目录 `.freehand`）。桥接器版本、CLI 路径、文件大小或修改时间变化会使缓存失效。模型列表和受限启动不触发这一步。时间戳没有改变的原地替换可以用 `--doctor` 强制复查。

每轮检查 Freehand 的 `session` 事件格式、schema、完整会话 ID、续聊标记和所在工作区。当前只确认了 schema 1；不认识的协议会中止，不猜测、不自动重发、不改用 Pi。CLI 可能在给出首个事件时已经开始执行，检查失败后也应先查看工作区。版本号变化不等于协议不兼容。

## 手动诊断（PowerShell）

在存放候选 EXE 的目录运行：

```powershell
.\FreehandOrca.exe --locate --json
.\FreehandOrca.exe --doctor --json
.\FreehandOrca.exe --doctor --check-orca --json
```

默认不调用模型，不写入配置。`--check-orca` 会额外询问正在运行的本机 Orca 的 Pi 模型目录；若 Pi 的命令已改回原版，探测的也是原版。它检查的是**当前安装的入口**，而非证明新候选 EXE 已被 Orca 启用。当前支持本机默认 Windows Orca 安装目录，未检测到时报告 `ORCA_VERSION_UNKNOWN`。版本检查失败或选项缺失返回非零。`--doctor` 不能证明完成了一轮模型调用。

- `CLI_MISSING` / `CLI_CONFIG`：运行 `--locate`，手动核实来源，确认后才执行 `FreehandOrca.exe --set-freehand '%LOCALAPPDATA%\Programs\Freehand\resources\freehand\freehand.exe'`。只接受明确、绝对的本机 CLI 路径。路径记录在 `orca-bridge/cli.json`，不会搜索项目或 PATH 里的同名文件。候选不会自动执行。`--set-freehand` 会启动指定的程序，请勿选择不可信文件。
- `MODEL_CONFIG`：请在 Freehand 内选择模型。`CLI_FLAGS` / `VERSION_UNKNOWN`：检查官方参数和版本；不要将不兼容程序强行加入缓存。
- `PI_ENTRY_CHANGED` / `ORCA_DISCOVERY_FAILED`：检查 Orca 是否运行、主机选择是否正确、Pi 的命令和 Chat 模式是否保持不变。不会自动改写 Orca 设置。
- `UNSUPPORTED_SCHEMA` / `MISSING_HEADER` / `SESSION_IDENTITY`：暂停操作并检查 Freehand 版本，补充脱敏的协议样本和回归测试后再升级。不要直接重发任务。

## 验收范围

在仓库运行 `python -I -B -m unittest discover -s tests -v` 可以离线回放模拟协议，不使用真实模型。完整验证需在独立目录新建 Pi Chat：先发随机标记，再不含标记地询问它。真实对话会消耗额度，不在自动检查中执行。Git 标签保存源码，不能自动替换已安装文件。如果上游已经不兼容，回退桥接也未必能解决。
