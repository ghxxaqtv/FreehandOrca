# 独立 Agent 身份调研（非 v2.0.0 发布）

核对环境为 Orca 1.4.324 Windows。`orca agent installed` 只识别已知 Agent；`agent launch --agent` 选择已存在的身份。Pi Chat 支持通过 `agentCmdOverrides.pi` 改写命令，并用 `--mode rpc`、`--session`、`--fork`、`--extension` 等调用外部程序。模型列表可以显示 `Freehand`，会话和派单标识仍是 `pi`。

该版本插件公开 API 提供架构内的面板、终端和已知 Agent 启动能力，未确认公开的原生结构化 Agent 注册点。Freehand 0.2.1 原生 Windows 的 ACP 命令提示需要 Unix sockets；单独启用 ACP 也不会自动新增 Orca 身份。因此没有修改安装包、伪造发行版本或声明已实装独立 `freehand` 身份。

独立身份需要 Orca 公开自定义 Agent 注册 API，或由其上游新增 Agent 描述、模型探测、结构化会话适配、图标、派单和迁移入口。稳定前保留 Pi 命令覆盖；若上游开放注册，优先复用这里的传输和测试，不跨身份覆盖已有聊天。
