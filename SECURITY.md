# Security and privacy / 安全与隐私

FreehandOrca runs locally with the permissions of the Windows user who launches it. **This is not a sandbox.** Use a trusted project, review local instructions, and keep a separate backup of valuable work. Do not run the bridge as Administrator merely to install it.

## What goes where

- The bridge hands the selected Freehand runtime your task, explicit system instructions, permitted project context, tools, attachments and results. Model requests use that runtime's configured service. This is not an offline model. Freehand handles login. Do not paste tokens or login URLs into issues or source files.
- Project trust is re-evaluated and does not by itself authorize arbitrary Pi extensions or MCP servers. Disable Orca automatic folder trust if you do not want registered projects used as an additional source of trust. An explicit Freehand denial takes precedence. Removing a project does not erase past chat data or revoke pre-existing manual grants.
- An approved extension or MCP server can execute code and access local resources. Hashes on entry points do not cover every transitive dependency. Only select known local installations. `--set-freehand` **executes** the supplied CLI to check it. A manifest validates integrity, not publisher identity.
- Profiles separate routing and session history, not Windows accounts, process privileges or project files. Keep `FREEHAND_HOME` outside projects and cloud-synced folders. The default is `%USERPROFILE%\.freehand`. Protect the whole directory, including `sessions`, `orca-bridge`, independent profile directories, transcripts and tool output. `account remove` disables routing; it does not delete data or sign out.
- Stopping a run is not a general undo operation. The bridge attempts recovery of unambiguous writes by its managed file tool only. Shell commands, MCP actions, external services and conflicting edits are not rolled back.

## Reporting a security issue

Use GitHub **Security → Report a vulnerability** if available, or ask the maintainer for a private contact channel in an issue without including sensitive details. Provide the bridge version, Windows/Orca/Freehand versions and a small synthetic example. Never attach real session logs, profile directories, authorization links, screenshots containing private data or complete environment dumps. Reproduce using a temporary folder and dummy content. This is an experimental project; start from the latest `main` source when checking fixes.

## 中文摘要

桥接器以启动它的 Windows 用户权限执行，并非沙箱。项目指令、附件和工具输出可能发送给选定模型。只运行自己核实的程序和扩展；项目受信不等于允许第三方代码执行。配置、登录和历史目录应置于仓库外。独立账号不隔离系统权限，停用不等于注销。取消只尝试还原能够明确归属的受管写入，不能撤销所有命令。请优先使用 GitHub 的私密安全报告入口；不可用时仅公开询问私下联系方式，不要公开日志、登录链接、凭证、真实对话或敏感复现材料。
