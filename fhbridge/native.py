"""One disposable worker per turn. Load the user's installed Freehand, not a copy of its harness."""

from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import sys
import threading
import uuid

from . import compat, context, edits

SUPPORTED = {'0.2.1'}


def runtime_path(exe):
    root = exe.parent / '_internal'
    return root if compat.local_file(root / 'freehand/runtime/agent.py') else None


def runtime(home):
    exe = compat.cli_file(compat.selected(home))
    root = runtime_path(exe)
    if not root:
        raise ValueError('Unsupported Freehand layout')
    # The installed package has Python source. No Pi harness or copied vendor source is bundled.
    sys.dont_write_bytecode = True
    if str(root) not in sys.path:
        sys.path.append(str(root))
    import freehand

    if (
        Path(freehand.__file__).resolve() != root / 'freehand/__init__.py'
        or freehand.__version__ not in SUPPORTED
    ):
        raise ValueError('Unsupported Freehand runtime')
    from freehand import session, hooks
    from freehand.runtime import agent

    return session, hooks, agent


def emit(kind, **data):
    raw = json.dumps(dict(type=kind, **data), ensure_ascii=True, allow_nan=False).encode() + b'\n'
    sys.stdout.buffer.write(raw)
    sys.stdout.buffer.flush()


class Routing:
    """Keep native provider history and tool IDs. Route extra calls through a per-call opaque token.

    Freehand 0.2.1's dispatcher only has a bash slot. The token never goes to bash or to the
    API. No remote argument or tool name is interpolated into shell text.
    """

    def __init__(self, provider, extras):
        self.provider = provider
        self.extras = extras
        self.live = {}
        self.used = set()

    def __getattr__(self, key):
        return getattr(self.provider, key)

    def digest(self, *args, **kwargs):
        items, calls, text = self.provider.digest(*args, **kwargs)
        commands = []
        for call in calls:
            name = call.get('name')
            if name not in self.extras.names:
                commands.append(call)
                continue
            handle = 'orca:' + secrets.token_hex(24)
            self.live[handle] = (name, call.get('arguments', '{}'))
            commands.append({**call, 'name': 'bash', 'arguments': json.dumps({'command': handle})})
        return items, commands, text

    def display(self, event):
        name = event['name']
        args = event.get('args') or {}
        command = args.get('command') if isinstance(args, dict) else None
        if isinstance(command, str) and command in self.live:
            name = self.live[command][0]
            args = {'description': name}
        return name, args


class Tools:
    def __init__(self, owned, plugins):
        self.owned = owned
        self.plugins = plugins
        self.specs = [edits.TOOL, *plugins.specs]
        self.names = {x['name'] for x in self.specs}
        if len(self.names) != len(self.specs) or self.names & {'bash', 'request_user_input'}:
            raise ValueError('Tool name collision')

    def call(self, name, raw):
        args = json.loads(raw)
        if not isinstance(args, dict):
            raise ValueError('Expected tool arguments')

        def execute():
            if name == 'orca_write_file':
                return self.owned.write(**args)
            return self.plugins.call(name, args)

        return self.plugins.guarded(name, args, execute)


def create_agent(module, folder, extra, before_request=None):
    class Hosted(module.Agent):
        def call_model(self):
            if before_request:
                before_request(self.cfg)
            return super().call_model()

        @property
        def tools(self):
            return [*super().tools, *extra.specs]

        def tool_bash(self, args, k):
            if isinstance(args, dict) and args.get('command') in self.provider.live:
                handle = args['command']
                if handle in self.provider.used:
                    return 'Call already consumed. No operation performed.'
                self.provider.used.add(handle)
                label, raw = self.provider.live[handle]
                try:
                    result = extra.call(label, raw)
                except Exception as exc:
                    result = f'{label}: operation failed ({type(exc).__name__})'
                self.journal('tool_result', tool=label, result=result)
                return result
            if str(args.get('command', '')).startswith('orca:'):
                return 'Invalid transport handle. No command executed.'
            bash = super().tool_bash
            return extra.plugins.guarded('bash', args, lambda: bash(args, k))

    agent = Hosted(folder)
    agent.log_to_stderr = False
    agent.start()
    agent.provider = Routing(agent.provider, extra)
    return agent


class Delivery:
    def __init__(self, agent, check_project=None):
        self.check_project = check_project
        self.agent = agent
        self.lock = threading.Lock()
        self.messages = []
        self.cancelled = False

    def controls(self):
        # os.read avoids a buffered-reader lock held by a daemon thread at interpreter shutdown.
        buf = bytearray()
        while True:
            block = os.read(0, 65536)
            if not block:
                self.cancelled = True
                self.agent.cancel()
                return
            buf.extend(block)
            while b'\n' in buf:
                raw, _, buf = buf.partition(b'\n')
                req = json.loads(raw)
                if req['op'] == 'abort':
                    self.cancelled = True
                    self.agent.cancel()
                    return
                if req['op'] == 'check' and self.check_project:
                    # Reuse the running interpreter. Nothing is enqueued by this preflight.
                    try:
                        allowed = self.check_project()
                    except (KeyError, ValueError, TypeError, OSError, RuntimeError):
                        allowed = False
                    emit('policy', trusted=bool(allowed), ticket=req['ticket'])
                if req['op'] == 'steer':
                    parts = context.image_items(req['images'])
                    with self.lock:
                        self.messages.append(req)
                    self.agent.queue_message(req['text'], parts)

    def unused(self):
        # Do not retry on the mere absence of an acknowledgement. Only return messages
        # positively removed from the native inbox, including any duplicate-text inputs.
        with self.lock:
            pending = self.agent.take_pending()
            if len(pending) != len(self.messages):
                return []
            if any(
                q != (msg['text'], context.image_items(msg['images'])) for q, msg in zip(pending, self.messages)
            ):
                return []
            return [msg['ticket'] for msg in self.messages]

    def observe(self, kind, data):
        if kind == 'stream' and data.get('event') == 'response.output_text.delta':
            emit('text', delta=data['data'].get('delta', ''))
        elif kind in ('tool_start', 'tool_end'):
            name, args = self.agent.provider.display(data)
            if kind == 'tool_start':
                emit(
                    kind,
                    name=name,
                    args={'description': args.get('description', '') if isinstance(args, dict) else ''},
                )
            else:
                emit(kind, name=name, result=str(data.get('result', ''))[-160:])
        elif kind == 'delivered':
            with self.lock:
                if self.messages and self.messages[0]['text'] == data.get('text'):
                    emit('delivered', ticket=self.messages.pop(0)['ticket'])


def hosted(home, req):
    from .integrations import Integrations

    session, hooks, module = runtime(home)
    cwd = Path.cwd().resolve()
    opts = dict(model=req['model'], reasoning_effort=req['level'])
    policy = req.get('policy', home)
    allowed = context.report(policy, cwd)['projectInstructions'] and not req['noContext']
    if allowed != req['trusted']:
        raise compat.Incompatible('TRUST_CHANGED', 'Trust changed while launching.')
    if session.sessions_dir().resolve() != home / 'sessions':
        raise ValueError('Unexpected Freehand home')
    sid = req['sid']
    if sid:
        if not compat.SID.fullmatch(sid):
            raise ValueError('Invalid session')
        folder = home / 'sessions' / sid
        if (
            folder.resolve() != folder
            or Path(compat.read_json(folder / 'config.json')['workdir']).resolve() != cwd
        ):
            raise ValueError('Wrong working directory')
        cfg = compat.read_json(folder / 'config.json')
        prior = context.had_project_context(folder, cfg)
        if not allowed and prior:
            raise compat.Incompatible('TRUST_REVOKED', 'Project trust revoked. Start a new session.')
    else:
        prior = False
        folder = session.create(cwd, interactive=False, overrides=opts)
        cfg = compat.read_json(folder / 'config.json')
        if Path(cfg['workdir']).resolve() != cwd:
            raise ValueError('Unexpected session workdir')
        # Never enable a Freehand session permission on the strength of a bridge-only decision.
        if not allowed and cfg.get('project_instructions'):
            cfg['project_instructions'] = False
            compat.save_json(folder / 'config.json', cfg)
    if allowed and not prior and not cfg.get('project_instructions'):
        compat.save_json(folder / 'orca-context.json', {'requiresRecheck': True})
    emit('session', schema=1, id=folder.name, resumed=bool(sid))
    owned = edits.Edits(cwd, folder / 'orca-turns' / uuid.uuid4().hex)
    with Integrations(req, policy, folder) as plugins:
        check = None
        if req.get('owner'):
            from . import accounts

            def check(cfg):
                accounts.validate_runtime(policy, home, req, cfg)

        agent = create_agent(module, folder, Tools(owned, plugins), check)
        session.apply_run_overrides(agent.cfg, opts)
        if check:
            check(agent.cfg)
        if session.credentials_problem(agent.cfg):
            emit('result', status='error', summary='Check your Freehand provider login.')
            return
        hooks.attach(agent, folder, cwd)

        def live_allowed():
            if check:
                check(agent.cfg)
            return not allowed or context.report(policy, cwd)['projectInstructions']

        delivery = Delivery(agent, live_allowed)
        agent.steerable = True
        agent.observer = delivery.observe
        # Only this running agent sees the Orca instructions. Never overwrite Freehand prompt.md.
        agent.prompt += '\n\nUse orca_write_file for workspace text edits whenever possible. Shell and external tool writes cannot be automatically reverted safely.'
        if req['instructions']:
            agent.prompt += '\n\n[Orca instructions and explicit skills]\n' + req['instructions']
        if plugins.prompt:
            agent.prompt += '\n\n' + plugins.prompt
        text = req['text']
        if text.startswith('/') and not req['noSkills']:
            from freehand import usercommands

            text = usercommands.expand(cwd, text, project=allowed, taken=()) or text
        if not sid or not agent.items or (allowed and not prior):
            text = session.context_block(cwd, project=allowed) + context.fork_text(req.get('fork')) + text
        parts = context.image_items(req['images'])
        threading.Thread(target=delivery.controls, daemon=True).start()
        status = 'error'
        summary = 'Freehand failed to complete.'
        try:
            status, summary = agent.submit(text, images=parts, clear_cancel=False, interactive=False)
        except (module.Cancelled, KeyboardInterrupt):
            status, summary = 'interrupted', 'Freehand stopped.'
        finally:
            cancelled = delivery.cancelled or status == 'interrupted'
            report = owned.finish(cancelled)
            if cancelled:
                emit('rollback', **report)
        counters = (
            'model_calls',
            'tool_calls',
            'input_tokens',
            'cached_tokens',
            'cache_write_tokens',
            'output_tokens',
            'cost_usd',
        )
        returned = delivery.unused() if req.get('ticketProtocol') and not cancelled else []
        emit(
            'result',
            status=status,
            summary=summary,
            usage={k: agent.meta.get(k, 0) for k in counters},
            **({'unusedTickets': returned} if returned else {}),
        )


def main(home):
    # Read exactly the first frame before starting the control reader; do not consume queued input.
    try:
        req = json.loads(sys.stdin.buffer.readline())
        # The worker only receives control frames after its ready event.
        emit('worker_ready')
        hosted(home, req)
    except Exception as e:
        code = getattr(e, 'code', type(e).__name__)
        emit('result', status='error', summary='Freehand native adapter: ' + str(code))
        if os.environ.get('FH_BRIDGE_TEST_TRACE') == '1':
            import traceback

            traceback.print_exc()
        return 1
    return 0
