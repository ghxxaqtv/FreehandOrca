# FreehandOrca

[中文](README.md) · [Progress / ACP notes](docs/progress.md) · [Security](SECURITY.md) · [MIT](LICENSE)

Use a locally installed Freehand runtime from **Orca's Pi Chat**. Orca handles worktrees, dispatch and the chat UI. Freehand handles model requests, tools and conversation state. This bridge implements Pi RPC without running the Pi model loop or modifying either application's installation.

**Source preview `v2.0.0-alpha.5` for Windows x64.** Tested with Windows 11, Orca 1.4.324 and Freehand 0.2.1. The bridge depends on internal Freehand interfaces. Revalidate before upgrading. This is not an ACP server.

## Before you start

Install Freehand separately, sign in and select a working model. The bridge supports native progress updates, readable tool descriptions, images, steering, session resume and forks across trusted Git worktrees. Prompts, attachments and tool results may reach the selected provider. Local history may contain sensitive information.

**This is not a sandbox.** Use trusted projects only. Tools run with your Windows permissions. Canceling a task does not undo arbitrary commands, external side effects or conflicting changes. See [Security](SECURITY.md) before enabling extensions or MCP servers.

## Build and connect (PowerShell)

Install Git, 64-bit Python 3.12, stable Rust 1.90 or newer with Cargo and the matching Windows linker. Node.js and the Pi extension loader are only needed for the optional Pi extension host. Use a new output directory.

```powershell
git clone https://github.com/ghxxaqtv/FreehandOrca.git
cd FreehandOrca
py -3.12 -m venv .venv
$py = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $py -m pip install -r requirements-build.txt
& $py -I -B build_rust.py dist\v2.0.0-alpha.5
$fh = (Resolve-Path .\dist\v2.0.0-alpha.5\FreehandOrca.exe).Path
& $fh --locate --json
& $fh --doctor --json
```

For `CLI_MISSING`, replace `$cli` below with the absolute path to the **trusted CLI**, not the desktop executable. The command runs the selected executable for validation, then saves the path in your Freehand profile. Skip this step for a working default installation.

```powershell
$cli = "$env:LOCALAPPDATA\Programs\Freehand\resources\freehand\freehand.exe"
& $fh --set-freehand $cli --json
& $fh --doctor --json
```

1. Save the current **Settings → Agents → Pi → Command** in Orca. Replace it with the actual full path printed by `$fh`. Keep the entire `FreehandRuntime` folder beside the executable.
2. Start a new **Pi Chat** and look for the Freehand model. `orca agent models --agent pi --json` checks discovery. Test in a disposable project first.
3. Restore the previous Pi command to disconnect. An optional [version launcher](docs/launcher.md) supports local installs and rollback.

## Profiles and development

`& $fh account add work` opens Freehand's own sign-in flow in an isolated profile. Use `& $fh account list --json` to get the exact `modelId` for Orca's `--model` option. Named chats stay pinned; `desktop` follows the desktop login. `account remove work` disables routing without deleting history. Profile separation does not isolate filesystem access.

- [Progress forwarding and ACP adaptation](docs/progress.md) · [Rust RPC](rust/src/main.rs) · [Native adapter](fhbridge/native.py)
- Build checks: `cargo test --locked --manifest-path rust/Cargo.toml` and `& $py -I -B tests\rust_offline.py $fh`.
- For integration tests with a custom Freehand installation, set `$env:BRIDGE_TEST_FREEHAND = $cli` first. The [Orca smoke test](tests/orca_smoke.py) uses a temporary profile, the real tools and a loopback model endpoint. See the [test guide](docs/rust-preview.md) and [account guide](docs/accounts.md) (Chinese).

`main` is the Rust default. `rust-rewrite` preserves the first public Rust version; `legacy-python` retains the Python v1.5.0 implementation. Early tags represent sanitized source history, not byte-for-byte reproductions of older builds.

[MIT](LICENSE) applies to the original bridge code and documentation. This project is independent of and not endorsed by Orca, Freehand, Pi or OpenAI. See [third-party terms](THIRD_PARTY.md).
