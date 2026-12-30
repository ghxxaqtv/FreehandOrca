# Scope and third-party components

The [MIT license](LICENSE) covers the original bridge implementation and documentation in this repository. It does not grant rights to third-party applications, services, models, accounts, names, or trademarks. FreehandOrca is independent and is not an official product of, sponsored by, or endorsed by Orca, Freehand, Pi or OpenAI.

- **Orca and Freehand** must be installed separately by the user. The bridge speaks the Pi JSONL RPC interface and loads modules from the selected local Freehand installation at run time. Those applications, their private login material and model weights are not shipped here. Internal Freehand interfaces are version-sensitive. Check applicable licenses, applicable local policy and service terms before use.
- **Optional integrations** use a local Node.js and Pi extension loader or separately configured MCP servers. These remain under their respective licenses. The bridge does not sublicense third-party extensions.
- **Rust** dependency versions are pinned in [rust/Cargo.lock](rust/Cargo.lock) and [launcher/Cargo.lock](launcher/Cargo.lock). Dependency source is not vendored. Use `cargo metadata --locked --format-version 1` in each crate for package license metadata.
- **Python** build packages are listed in [requirements-build.txt](requirements-build.txt). Local builds use Python 3.12 and PyInstaller; their runtimes and components may be included in local build output. This repository publishes source, not prebuilt binaries. Before distributing builds, review each included component's license, notices, source obligations and any applicable exceptions separately.

本项目仅授权原创桥接代码和文档，不分发或授权第三方应用、服务、商标、模型权重及登录信息。若自行分发二进制产物，需另行核对运行时和依赖项的授权及声明要求。
