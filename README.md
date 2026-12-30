# FreehandOrca

[English](README.en.md) · [任务进度 / OpenBot ACP 参考](docs/progress.md) · [安全与隐私](SECURITY.md) · [MIT](LICENSE)

在 **Orca 的 Pi Chat** 中使用本机 Freehand。Orca 负责工作树、派单和聊天界面；Freehand 负责模型、会话与工具。桥接器使用 Pi RPC 协议，不启动 Pi 的模型循环，也不修改 Orca 或 Freehand 安装包。

**Windows x64 · 源码预览版 `v2.0.0-alpha.4`**。验证环境为 Windows 11、Orca 1.4.324、Freehand 0.2.1。依赖 Freehand 内部接口；其他版本须重新验证。不是官方产品，也不是 ACP 服务端。

## 使用前须知

- **这是源码仓库**。使用者需自行安装并登录 Freehand，选择可用模型。不会下载模型或自动导入其他账号的凭证。
- 支持原生进度汇报、工具描述、图片、任务中插话、历史恢复及同仓受信工作树间的分叉。消息和附件可能发送给已选模型，历史会保存在本机。
- 信任项目和批准扩展是两件事。只在可信目录运行；工具能以当前系统用户权限读写文件。取消不会撤销任意 Shell、MCP 或外部程序的操作。

## 快速开始（PowerShell）

准备 Git、64 位 Python 3.12、Rust stable（至少 1.90，含 Cargo）和对应的 Windows 链接工具。可选的 Pi 扩展宿主还需要 Node.js 和 Pi 的扩展加载器。构建目录必须尚不存在。

```powershell
git clone https://github.com/ghxxaqtv/FreehandOrca.git
cd FreehandOrca
py -3.12 -m venv .venv
$py = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $py -m pip install -r requirements-build.txt
& $py -I -B build_rust.py dist\v2.0.0-alpha.4
$fh = (Resolve-Path .\dist\v2.0.0-alpha.4\FreehandOrca.exe).Path
& $fh --locate --json
& $fh --doctor --json
```

如果 `--doctor` 返回 `CLI_MISSING`，将 `$cli` 改为**已核实的 Freehand CLI 路径**，不是桌面应用的 EXE。`--set-freehand` 会运行这个文件进行验证；路径记在当前 Freehand 配置目录中。默认安装无需此步。

```powershell
$cli = "$env:LOCALAPPDATA\Programs\Freehand\resources\freehand\freehand.exe"
& $fh --set-freehand $cli --json
& $fh --doctor --json
```

1. 记下 Orca → 设置 → 智能体 → Pi → 命令原值，填入 `$fh` 的**实际绝对路径**，保存。不要把 `$fh` 变量名直接填入界面，也不要只复制 EXE，`FreehandRuntime` 目录必须放在旁边。
2. 新建 **Pi → Chat**，确认模型标记为 Freehand。通过 `orca agent models --agent pi --json` 可检查模型列表。先在没有重要数据的测试项目里使用。
3. 恢复原 Pi：改回之前的命令，重新打开 Chat。若要并存多个版本，请看[固定启动器与回退](docs/launcher.md)。

## 查阅与开发

| 需求 | 入口 |
|---|---|
| Freehand 原生进度、工具描述与 ACP 移植 | [进度机制及回归测试](docs/progress.md) |
| 分别登录、按模型选择账号、查找历史 | [账号指南](docs/accounts.md) |
| 工作树信任、扩展和 MCP | [权限与数据边界](docs/integrations.md) |
| Rust 核心、Python 适配层、构建及测试 | [开发指南](docs/rust-preview.md) |
| 启动器、版本切换、会话存储 | [部署指南](docs/launcher.md) |

`main` 是默认 Rust 分支。`rust-rewrite` 保留首次公开时的 Rust 版本，`legacy-python` 保留 v1.5.0 参考实现。早期标签为去除机器路径及私人署名后重建的源码历史，不是旧二进制的逐字节复现。

[MIT 许可证](LICENSE) 只覆盖本项目原创代码与文档。项目独立于 Orca、Freehand、Pi 和 OpenAI，未获其官方背书。第三方软件和服务遵循各自条款，见[第三方说明](THIRD_PARTY.md)。
