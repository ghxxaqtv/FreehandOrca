# Orca 按 ChatGPT 账号派单 · Rust v2.0.0-alpha.4

本功能只在 **alpha.2 或更新的兼容版本**生效。构建、解压或运行 `account list` 不会切换已安装的桥接器。先检查所用 EXE 的 `--version`。通过[固定入口](launcher.md)部署后可将下文的 `$fh` 改为该入口。未切换时，当前 Orca 不会显示新选项。

## 创建两个独立身份（PowerShell）

```powershell
$fh = (Resolve-Path .\dist\v2.0.0-alpha.4\FreehandOrca.exe).Path
& $fh --version
& $fh account list
& $fh account add a     # 在官方浏览器授权页核对并登录账号 A，完成后再执行下一条
& $fh account add b     # 在浏览器选择另一账号 B，并允许 ChatGPT 套餐使用
& $fh account status
```

- `desktop` 是原来的默认入口，使用主 `FREEHAND_HOME`（通常为 `%USERPROFILE%\.freehand`）。**它仍跟随 Freehand 桌面活跃账号**，以前的聊天不迁移。即使 A 已登录桌面，要让 Orca 的 A 不受桌面切号影响，也请在 `account add a` 里重新授权一次。直接运行普通 `freehand login` 不是给桥接器增加独立账号。
- `add` 在新的专用 `FREEHAND_HOME` 内调用已配置的 Freehand CLI `login --new-account`。不复制现有登录，不代替用户授权。浏览器没打开时按终端里的 Freehand 提示操作；不要分享授权链接。两次授权应串行完成。已注册过的命名身份不能再用另一个别名登记。`account status` 只检查本地登录及身份一致性，不在线验证订阅、额度或模型权限。
- 别名支持 1–32 个字母、数字、下划线、短横线及中文，不以 `-` 开头，不区分大小写判重；命令使用登记时的原名。推荐 `a`、`b`、`work`。别名会在 Orca 显示，不建议用邮箱、密钥等。注册时复制**模型名称与推理档位**，强制走官方 ChatGPT Responses 服务，不复制自定义网关或 API Key。请先在桌面选好两个账号都可用的 ChatGPT 模型。

## 选择、派单和续聊

新版上线后，在 Orca **Pi → Chat** 新建聊天，从模型菜单选择带 `· a` 或 `· b` 的条目。最好明确指定 `--model`；Orca 已保存的模型选择可能覆盖桥接器默认值。以 `account list --json` 返回的 `modelId` 为准；非 ASCII 别名的 ID 使用随机短标识。使用 `orca agent models --agent pi --json` 核对当前 Orca 实际能看到的列表。

```powershell
$rows = (& $fh account list --json | ConvertFrom-Json).accounts
$mid = ($rows | Where-Object { $_.name -eq 'b' -and $_.enabled }).modelId
if (-not $mid) { throw '账号 b 未启用' }
# 把目录替换为已经添加到 Orca 的工作树；这一条会发送真实任务。
orca agent launch --agent pi --surface chat --worktree 'path:D:\your-project' --model $mid --prompt '只阅读 README 并概括要点' --json
```

如果注册时模型是 `gpt-6.3-astra`，`a` 对应 `freehand/acct-a-gpt-6.3-astra`，`b` 对应 `freehand/acct-b-gpt-6.3-astra`。这是本地路由 ID，模型实际收到的是 `gpt-6.3-astra`。两个账号可以并行；若两单都要写代码，仍建议使用不同工作树。

```powershell
& $fh account use b         # 新建且未指定模型的聊天默认使用 b
& $fh account use desktop   # 恢复原默认，不更改桌面登录
& $fh account login b       # 重新授权原来的 b，不允许改绑给其他人
& $fh account remove b      # 停用，不注销、不删除本地数据；须先移开默认值
& $fh account enable b      # 校验原身份后再启用
& $fh account sessions b    # 显示该账号的桥接日志和原生会话目录
```

- 新聊天发送前可选账号，首轮开始后、恢复时、Fork 时不能跨账号改绑；换账号请新开 Chat。插话、排队和后续工具轮次沿用当前身份。账号停用、登录丢失、身份不匹配、网关被改时不改投桌面或其他账号，也不自动重试任务。已发往服务的请求不能撤回。`ACCOUNT_LOGIN_REQUIRED` 请重登原账号，`ACCOUNT_CHANGED` 请核实身份，`ACCOUNT_PROVIDER_CHANGED` 请检查该独立配置是否被修改。
- 注册表：`<主目录>\orca-bridge\accounts.json`（别名、随机目录 ID、模型、启用状态、默认选择、用于身份比对的摘要，不存令牌）。每个账号：`<主目录>\orca-bridge\accounts\<随机 ID>\`，里面的 `orca-bridge\sessions\*.jsonl` 和 `sessions\<原生 ID>\transcript.json` 分别是桥接和原生会话。固定启动器 1.0 的 `session-paths` 仍只枚举主目录。不要公开打包账号目录，其中有 Freehand 自己管理的登录文件和对话。
- 项目信任、显式拒绝、扩展/MCP 审批从主配置检查；独立身份的用户级设置、个人技能和会话分开。独立目录是**路由隔离，不是操作系统沙箱**；仍是同一 Windows 用户、同一个工作目录权限。切回 alpha.1 或 v1 不会删除新数据，但旧版不能恢复这些独立聊天。

## 离线验证

```powershell
# 从仓库根目录执行
.\.venv\Scripts\python.exe -I -B tests\clients_accounts.py $fh --orca
python -I -B tests\orca_smoke.py $fh
```

第一条另行在临时目录打包测试适配器，模拟两个身份和本地 Responses 服务，使用真实 Rust 主程序、Freehand 运行时、Orca 独立实例；还用发行包检查未登录时拒绝发送。第二条直接验收完整发行包的默认入口。都不登录真实账号。模型发现、并发、恢复、身份变更、错误配置和禁用可以离线验证；真实浏览器授权和两份 ChatGPT 套餐的可用性须由账号持有人验收。
