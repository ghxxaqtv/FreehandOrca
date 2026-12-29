"""Explicit code approvals. Never auto-load discovered Pi extensions or MCP servers."""

from __future__ import annotations

from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import threading
import uuid

from .compat import Incompatible, local_file, read_json, save_json

# Orca 1.4.324 bundled scripts on this machine. A filename match alone is not trust.
BUILTIN = {
    'orca-background-compaction.ts': 'd6738cf55e157b7e29e895011830bcea81cb2b676d92ac99c61dab2d9432f3b9',
    'orca-background-work.ts': 'b417d22950c7cd431356d802f12a67f92ad18f3edba5b43e4304236e0c6cfcd2',
}


def key(value):
    raw = json.dumps(value, sort_keys=True, separators=(',', ':')).encode()
    return hashlib.sha256(raw).hexdigest()


def file_key(file):
    if not local_file(file) or file.stat().st_size > 4 * 1024 * 1024:
        raise Incompatible('UNTRUSTED_FILE', 'Use a canonical local file.')
    return hashlib.sha256(file.read_bytes()).hexdigest()


def permissions(home):
    path = home / 'orca-bridge' / 'approvals.json'
    return read_json(path) if path.exists() else {'extensions': {}, 'mcp': {}}


def spec_at(path, name):
    file_key(path)
    spec = read_json(path)['mcpServers'][name]
    if not isinstance(spec, dict) or bool(spec.get('command')) == bool(spec.get('url')):
        raise ValueError('Expected exactly one MCP command or URL.')
    if spec.get('command'):
        exe = Path(spec['command'])
        if not local_file(exe) or exe.suffix.lower() not in ('.exe', ''):
            raise Incompatible('MCP_EXECUTABLE', 'Specify an absolute local executable for stdio MCP.')
    if any(spec.get(k) for k in ('auth', 'oauth', '_literal')):
        raise Incompatible('MCP_AUTH', 'This MCP configuration requires a different authentication method.')
    return spec


def approve(home, args):
    policy = permissions(home)
    if args.approve_extension:
        file = args.approve_extension
        if file.suffix.lower() not in ('.js', '.ts', '.mjs', '.cjs', '.mts', '.cts'):
            raise ValueError('Expected one explicit JS/TS extension file.')
        policy['extensions'][str(file)] = file_key(file)
    elif args.approve_mcp:
        path = args.approve_mcp
        name = args.server
        if not isinstance(name, str) or not re.fullmatch('[a-zA-Z0-9_-]{1,60}', name):
            raise ValueError('A specific server name is required.')
        spec = spec_at(path, name)
        policy['mcp'].setdefault(str(path), {})[name] = key(spec)
    elif args.revoke:
        if args.server:
            policy['mcp'].get(str(args.revoke), {}).pop(args.server, None)
        else:
            policy['extensions'].pop(str(args.revoke), None)
    else:
        return {'extensions': list(policy['extensions']), 'mcp': {k: list(v) for k, v in policy['mcp'].items()}}
    save_json(home / 'orca-bridge' / 'approvals.json', policy)
    return {'ok': True}


def node_paths():
    roots = [os.environ.get('NVM_SYMLINK')]
    if os.environ.get('ProgramFiles'):
        roots.append(Path(os.environ['ProgramFiles']) / 'nodejs')
    for root in roots:
        if not root or not Path(root).is_absolute():
            continue
        node = (Path(root) / 'node.exe').resolve()
        loader = node.parent / 'node_modules/@earendil-works/pi-coding-agent/dist/core/extensions/loader.js'
        if local_file(node) and local_file(loader):
            return node, loader
    raise Incompatible('EXTENSION_RUNTIME_MISSING', 'Install the Windows Node.js Pi extension loader.')


def options(args, home, cwd, trusted):
    policy = permissions(home)
    extension_files = []
    base = Path(os.environ.get('APPDATA', str(Path.home() / 'AppData/Roaming'))) / 'Orca/pi-native-chat'
    if not args.no_extensions:
        for value in args.extension or []:
            file = (cwd / value).absolute()
            digest = file_key(file)
            builtin = file.parent == base and BUILTIN.get(file.name) == digest
            if not builtin and policy['extensions'].get(str(file)) != digest:
                raise Incompatible(
                    'EXTENSION_APPROVAL_REQUIRED', f'Approval needed for {file.name}. No extension started.'
                )
            extension_files.append({'path': str(file), 'sha256': digest})
        if extension_files:
            node_paths()
    configs = {}
    mcp_grants = {}
    blocked = []
    if not args.no_mcp:
        agent_dir = Path(
            (args.agent_dir or [None])[-1] or os.environ.get('PI_CODING_AGENT_DIR') or Path.home() / '.pi/agent'
        )
        files = [agent_dir / 'mcp.json']
        if trusted:
            files.append(cwd / '.pi/mcp.json')
        for file in files:
            if not file.exists():
                continue
            file_key(file)
            docs = read_json(file).get('mcpServers', {})
            for name, entry in docs.items():
                # A project override must not silently re-enable the user's global server.
                configs.pop(name, None)
                mcp_grants.pop(name, None)
                if (
                    not isinstance(entry, dict)
                    or entry.get('enabled') is False
                    or entry.get('exposure') == 'hidden'
                ):
                    continue
                if policy['mcp'].get(str(file), {}).get(name) != key(entry):
                    blocked.append(name)
                    continue
                config = spec_at(file, name)
                if config != entry:
                    raise Incompatible('MCP_CHANGED', 'MCP configuration changed during validation.')
                configs[name] = config
                mcp_grants[name] = str(file)
    return {'extensions': extension_files, 'mcp': configs, 'mcpGrants': mcp_grants, 'skippedMcp': blocked}


def recheck(home, req):
    # Recheck on use (also after a follow-up has been waiting in the queue).
    grants = permissions(home)
    base = Path(os.environ.get('APPDATA', str(Path.home() / 'AppData/Roaming'))) / 'Orca/pi-native-chat'
    for ext in req['extensions']:
        path = Path(ext['path'])
        digest = file_key(path)
        if digest != ext['sha256'] or not (
            (path.parent == base and BUILTIN.get(path.name) == digest)
            or grants['extensions'].get(str(path)) == digest
        ):
            raise Incompatible('EXTENSION_APPROVAL_REQUIRED', 'Extension approval missing or stale.')
    for name, spec in req['mcp'].items():
        source = req['mcpGrants'][name]
        if grants['mcp'].get(source, {}).get(name) != key(spec) or spec_at(Path(source), name) != spec:
            raise Incompatible('MCP_CHANGED', 'Server approval missing or stale.')


class ExtensionHost:
    def __init__(self, req):
        node, loader = node_paths()
        env = {k: v for k, v in os.environ.items() if k.upper() not in ('NODE_OPTIONS', 'NODE_PATH')}
        if req.get('background'):
            env['ORCA_PI_BACKGROUND_WORK_DIR'] = req['background']
        self.proc = subprocess.Popen(
            [node, Path(__file__).with_name('extensions.mjs'), loader],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            env=env,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
        )
        self.results = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()
        try:
            initial = self.rpc(
                'start',
                extensions=req['extensions'],
                id=req['bridgeId'],
                file=req['bridgeFile'],
                text=req['text'],
                prompt=req['instructions'],
                images=req['images'],
                model=req['model'],
                level=req['level'],
                resume=bool(req['sid']),
            )
            self.specs = initial['tools']
            self.prompt = initial['prompt']
        except Exception:
            self.close()
            raise

    def _read(self):
        from .native import emit

        try:
            for raw in self.proc.stdout:
                data = json.loads(raw)
                if data.get('ui'):
                    ui = data['ui']
                    if ui.get('method') in ('setStatus', 'notify'):
                        emit('plugin_ui', data=ui)
                else:
                    self.results.put(data)
        finally:
            self.results.put(None)

    def rpc(self, op, **data):
        self.proc.stdin.write(json.dumps(dict(op=op, **data)).encode() + b'\n')
        self.proc.stdin.flush()
        try:
            resp = self.results.get(timeout=30)
        except queue.Empty:
            resp = None
        if not resp or 'result' not in resp:
            raise Incompatible('EXTENSION_FAILED', 'An approved extension did not accept the operation.')
        return resp['result']

    def close(self):
        try:
            if self.proc.poll() is None:
                self.rpc('end')
        except (ValueError, OSError):
            pass
        finally:
            self.proc.stdin.close()
            try:
                self.proc.wait(2)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            self.proc.stdout.close()


class Integrations(ExitStack):
    def __init__(self, req, home, folder):
        super().__init__()
        self.specs = []
        self.prompt = ''
        self.host = None
        self.servers = {}
        self.request = req
        recheck(home, req)

    def __enter__(self):
        try:
            req = self.request
            if req['extensions']:
                self.host = ExtensionHost(req)
                self.callback(self.host.close)
                self.specs.extend(self.host.specs)
                self.prompt = self.host.prompt.removeprefix(req['instructions'])
            for name, spec in req['mcp'].items():
                from freehand import mcp

                server = self.enter_context(mcp.Client(name, spec, timeout=20))
                for tool in server.tools():
                    exposure = spec.get('toolExposure', {}).get(tool['name'], spec.get('exposure', 'direct'))
                    if exposure == 'hidden':
                        continue
                    ident = 'mcp__' + name + '__' + tool['name']
                    if not re.fullmatch('[A-Za-z0-9_-]{1,64}', ident):
                        raise ValueError('Unsupported MCP tool name.')
                    self.specs.append(
                        dict(
                            type='function',
                            name=ident,
                            description=tool.get('description') or ident,
                            parameters=tool.get('inputSchema') or {'type': 'object', 'properties': {}},
                        )
                    )
                    self.servers[ident] = (server, tool['name'])
            return self
        except Exception:
            self.close()
            raise

    def guarded(self, name, args, execute):
        if not self.host:
            return execute()
        call = {'name': name, 'args': args, 'id': uuid.uuid4().hex}
        self.host.rpc('before', **call)
        text = execute()
        result = self.host.rpc('after', text=text, **call)
        return '\n'.join(x.get('text', '') for x in result['content'] if x.get('type') == 'text')

    def call(self, name, args):
        from freehand import mcp

        if name in self.servers:
            server, tool = self.servers[name]
            return mcp.result_text(server.call(tool, args))
        result = self.host.rpc('execute', id=uuid.uuid4().hex, name=name, args=args)
        return mcp.result_text(result)
