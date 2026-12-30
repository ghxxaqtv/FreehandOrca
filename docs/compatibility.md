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

- `CLI_MISSING` / `CLI_CONFIG`：运行 `--locate`，手动核实来源，确认后才执行 `FreehandOrca.exe --set-freehand "$env:LOCALAPPDATA\Programs\Freehand\resources\freehand\freehand.exe"`。只接受明确、绝对的本机 CLI 路径。路径记录在 `orca-bridge/cli.json`，不会搜索项目或 PATH 里的同名文件。候选不会自动执行。`--set-freehand` 会启动指定的程序，请勿选择不可信文件。
- `MODEL_CONFIG`：请在 Freehand 内选择模型。`CLI_FLAGS` / `VERSION_UNKNOWN`：检查官方参数和版本；不要将不兼容程序强行加入缓存。
- `PI_ENTRY_CHANGED` / `ORCA_DISCOVERY_FAILED`：检查 Orca 是否运行、主机选择是否正确、Pi 的命令和 Chat 模式是否保持不变。不会自动改写 Orca 设置。
- `UNSUPPORTED_SCHEMA` / `MISSING_HEADER` / `SESSION_IDENTITY`：暂停操作并检查 Freehand 版本，补充脱敏的协议样本和回归测试后再升级。不要直接重发任务。

## 验收范围

在仓库运行 `python -I -B -m unittest discover -s tests -v` 可以离线回放模拟协议，不使用真实模型。完整验证需在独立目录新建 Pi Chat：先发随机标记，再不含标记地询问它。真实对话会消耗额度，不在自动检查中执行。Git 标签保存源码，不能自动替换已安装文件。如果上游已经不兼容，回退桥接也未必能解决。

## 发布、回退和诊断（v1.3.0 起）

**以下命令会在指定目录替换安装文件，必须在明确要部署时才运行。** 默认不会执行；不下载新版本。先关掉正在使用该安装目录的聊天。请从单独的受信任发行目录运行，保留同目录 `release.json`，路径必须是规范化后的绝对本机路径（不要用 Windows 8.3 短路径）。例如以下用的是测试目录而非生产目录：

```powershell
$dest = '.\build\sandbox'
.\FreehandOrca.exe --status-at $dest --json
.\FreehandOrca.exe --deploy-to $dest --json
# 安装另一版之后，从发行目录（而非安装目录）可切回上一个版本：
.\FreehandOrca.exe --rollback-at $dest --json
.\FreehandOrca.exe --diagnostics --json
```

- 支持新的安装目录、已有受管安装和本机已核验的两份 v1.0.4 构建。未知 EXE、已变更的文件、替换失败或校验不匹配会拒绝覆盖。v1.0.4 的 `freehand_pi.py` 会保留在原位并验证，不要手工删除。只操作桥接目录，不修改 Orca、Pi 或 Freehand 的安装和设置。
- 部署时检查候选清单、CLI 和模型配置，保留旧版到目标下的 `.fh-versions`，落盘切换意图并原子替换 EXE，使用临时配置执行版本和 RPC 检查。失败尝试复原，返回 `UPDATE_REVERTED`；`RECOVERY_PENDING` 表示复原未完成。因中断而留有 `pending.json` 时，再次运行 `--rollback-at` 会**只恢复**到上次操作前的状态。`action: recovered` 不表示安装完成。请核实 `--status-at` 后再决定下一步。`--rollback-at` 平时只在当前/上一个版本之间切换，无历史时拒绝。备份不自动清理。
- 完整性校验不提供发布者身份保证；只使用自己构建的包和本人管理的安装目录。`--deploy-to` 不自动配置 Orca 入口，未提供从网络更新的功能。
- 本地诊断位于 `$FREEHAND_HOME/orca-bridge/diagnostics`，只记录时间、桥接版本和固定事件码，不记录聊天、路径、凭证、工具参数或原始输出。按 UTC 天分文件，每日约 64 KiB，首次写入新日期时保留近 7 天，查看最多 50 条。正常的 Orca / Freehand 会话存储不属于这些诊断日志。
- `python -I -B tests/release_smoke.py <候选exe> --previous <上一版exe>` 在临时文件夹验证实际切换、重复部署和回退；`--legacy-dir <旧版目录>` 可验证本机 v1.0.4。仅读 CLI 帮助和版本，不发送任务。
