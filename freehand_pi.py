"""Orca's Pi JSONL RPC surface, backed solely by Freehand's headless CLI.

No Pi SDK, extension loader, agent loop, shell interpolation, or model API.
Use: python -I freehand_pi.py --mode rpc
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import time
import uuid

# -I omits the script directory. Never search the user's workspace for bridge modules.
if not getattr(sys, 'frozen', False):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from fhbridge import VERSION, compat, diagnostics, releases
from fhbridge.compat import SID, read_json

HOME = Path(os.environ.get('FREEHAND_HOME') or Path.home() / '.freehand').resolve()
ROOT = HOME / 'orca-bridge' / 'sessions'
TAG = 'freehand.orca.v1'
LEVELS = ('low', 'medium', 'high', 'xhigh', 'max')
def now():
    return int(time.time() * 1000)


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def line(value):
    return (json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False) + '\n').encode('utf-8')


def stop_tree(p):
    if p is None or p.poll() is not None:
        return
    if os.name == 'nt':
        try:
            subprocess.run([str(Path(os.environ['SystemRoot']) / 'System32' / 'taskkill.exe'),
                            '/PID', str(p.pid), '/T', '/F'], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=subprocess.CREATE_NO_WINDOW, timeout=5, check=True)
        except (OSError, subprocess.SubprocessError):
            if p.poll() is None:
                p.kill()
    else:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def usage_diff(after, before):
    def diff(k):
        return max(0, (after.get(k) or 0) - (before.get(k) or 0))
    n, cached, written, out = (diff(k) for k in ('input_tokens', 'cached_tokens', 'cache_write_tokens', 'output_tokens'))
    return dict(input=max(0, n - cached - written), output=out, cacheRead=cached,
                cacheWrite=written, totalTokens=n + out,
                cost=dict(input=0, output=0, cacheRead=0, cacheWrite=0, total=round(diff('cost_usd'), 8)))


def model_info(model_id):
    try:
        meta = read_json(HOME / 'models.json').get('models', {}).get(model_id, {})
    except (OSError, ValueError):
        meta = {}
    return dict(provider='freehand', id=model_id, name='Freehand · ' + (meta.get('display_name') or model_id),
                api='freehand-cli', baseUrl='local://freehand', input=['text'],
                reasoning=True, thinkingLevelMap={**dict.fromkeys(['off', 'minimal']), **{v:v for v in LEVELS}},
                contextWindow=meta.get('context_window') or 128000,
                maxTokens=meta.get('max_output_tokens') or 16384,
                cost=dict(input=0, output=0, cacheRead=0, cacheWrite=0))


class Journal:
    """A local UI transcript for Orca. Never sent back to Freehand as context."""
    def __init__(self, args, model_id, level):
        self.cwd = Path.cwd().resolve()
        self.entries = []
        self.model_id, self.level = model_id, level
        self.sid, self.usage, self.file = None, {}, None
        self.id = str(uuid.uuid4())
        self.path = ROOT / (stamp().replace(':', '-').replace('.', '-') + '_' + self.id + '.jsonl')
        if args.session:
            self.path = Path(args.session)
            if (not self.path.is_absolute() or self.path.resolve().parent != ROOT.resolve()
                or self.path.suffix != '.jsonl' or not self.path.is_file() or self.path.is_symlink()):
                raise ValueError('Only a Freehand bridge session can be resumed. Open a new chat for this folder.')
            if not args.no_session:
                self.lock()
            with self.path.open('rb') as src:
                header = json.loads(src.readline())
                if (header.get('bridge') != TAG or header.get('type') != 'session'
                    or Path(header['cwd']).resolve() != self.cwd):
                    raise ValueError('Different workspace or non-bridge session. Start a new chat.')
                self.id = header['id']
                self.model_id = header['model']
                self.level = header['level']
                for raw in src:
                    entry = json.loads(raw)
                    if entry.get('parentId') != self.leaf:
                        raise ValueError('This session has changed branches. Refusing to replay a different history.')
                    self.entries.append(entry)
                    if entry['type'] == 'custom' and entry.get('customType') == TAG:
                        self.sid, self.usage = entry['data']['id'], entry['data']['usage']
                    if entry['type'] == 'thinking_level_change':
                        self.level = entry['thinkingLevel']
            if self.sid:
                self.check_cwd(self.sid)
            if not args.no_session:
                self.file = self.path.open('ab', buffering=0)
        elif not args.no_session:
            ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.lock()
            self.file = self.path.open('xb', buffering=0)
            self.file.write(line(dict(type='session', version=3, id=self.id, timestamp=stamp(),
                                      cwd=str(self.cwd), bridge=TAG, model=model_id, level=level)))

    def lock(self):
        # OS lock, released even if the process exits unexpectedly.
        self.guard = self.path.with_suffix('.lock').open('a+b')
        self.guard.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.guard.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError('This Freehand chat is already open.') from exc

    def check_cwd(self, sid):
        if not isinstance(sid, str) or not SID.fullmatch(sid):
            raise ValueError('Invalid Freehand session ID.')
        path = HOME / 'sessions' / sid
        if (path.resolve() != path or Path(read_json(path / 'config.json')['workdir']).resolve() != self.cwd):
            raise ValueError('Freehand session belongs to another workspace.')

    @property
    def leaf(self):
        return self.entries[-1]['id'] if self.entries else None

    def add(self, kind, **attrs):
        entry = dict(type=kind, id=uuid.uuid4().hex[:12], parentId=self.leaf, timestamp=stamp(), **attrs)
        if self.file:
            self.file.write(line(entry))
        self.entries.append(entry)

    def bind(self, sid, usage):
        if self.sid and self.sid != sid:
            raise ValueError('Freehand returned an unexpected session ID.')
        if not self.sid:
            self.check_cwd(sid)
        self.sid, self.usage = sid, usage
        self.add('custom', customType=TAG, data={'id':sid, 'usage':usage})

    def history(self, since):
        start = 0
        if since is not None:
            start = next((i+1 for i, e in enumerate(self.entries) if e['id'] == since), None)
            if start is None:
                raise ValueError('Unknown entry ID.')
        return {'entries':self.entries[start:], 'leafId':self.leaf}

    def messages(self):
        return [e['message'] for e in self.entries if e['type'] == 'message']

    def stats(self):
        msgs = self.messages()
        tokens = usage_diff(self.usage, {})
        cost = tokens.pop('cost')['total']
        tokens['total'] = tokens.pop('totalTokens')
        return dict(sessionFile=str(self.path), sessionId=self.id, tokens=tokens, cost=cost,
                    userMessages=sum(m['role']=='user' for m in msgs),
                    assistantMessages=sum(m['role']=='assistant' for m in msgs),
                    totalMessages=len(msgs), toolCalls=self.usage.get('tool_calls') or 0,
                    toolResults=sum(m['role']=='toolResult' for m in msgs))


class Run:
    """Translate one Freehand turn, including tool activity, to Pi events. Never execute a tool here."""
    def __init__(self, bridge):
        self.bridge, self.log = bridge, bridge.log
        self.emit = bridge.emit
        self.reply = None
        self.text = ''
        self.turn = []
        self.tools = []
        self.completed = []
        self.usage = usage_diff({}, {})
        self.session_seen = False
        self.result = None

    def begin(self, prompt):
        self.emit('agent_start')
        self.emit('turn_start')
        self.message(dict(role='user', content=[dict(type='text', text=prompt)], timestamp=now()))

    def message(self, m, started=False):
        if not started:
            self.emit('message_start', message=m)
        self.log.add('message', message=m)
        self.turn.append(m)
        self.emit('message_end', message=m)

    def start_reply(self):
        if self.reply is None:
            self.reply = dict(role='assistant', content=[], timestamp=now(), stopReason='pending',
                              provider='freehand', model=self.log.model_id, api='freehand-cli',
                              thinkingLevel=self.log.level, usage=self.usage)
            self.emit('message_start', message=self.reply)

    def update(self, kind, **params):
        self.emit('message_update', usage=self.usage,
                  assistantMessageEvent=dict(type=kind, contentIndex=0, **params))

    def delta(self, text):
        if not text:
            return
        self.start_reply()
        if not self.text:
            self.update('text_start')
        self.text += text
        self.update('text_delta', delta=text)

    def close_reply(self, reason, error=None, call=None):
        self.start_reply()
        msg = self.reply
        msg.update(stopReason=reason, usage=self.usage)
        if self.text:
            self.update('text_end', content=self.text)
            msg['content'].append({'type':'text','text':self.text})
        if error:
            msg['errorMessage'] = error
        if call:
            msg['content'].append(call)
        self.message(msg, started=True)
        self.reply, self.text = None, ''
        return msg

    def tool_start(self, name, args):
        # Tool calls already run inside Freehand. Do not mirror command lines, credentials or file contents.
        ident = 'fh_' + uuid.uuid4().hex[:16]
        label = 'freehand_' + re.sub('[^a-zA-Z0-9_-]', '_', name)[:80]
        desc = args.get('description') if isinstance(args, dict) else None
        display = {'description':desc[:240]} if isinstance(desc, str) and desc else {}
        call = dict(type='toolCall', id=ident, name=label, arguments=display)
        assistant = self.close_reply('toolUse', call=call)
        self.tools.append((ident, name, label, now(), assistant))
        self.emit('tool_execution_start', toolCallId=ident, toolName=label, args=display)

    def tool_end(self, name, result='', interrupted=False):
        pos = next((i for i, t in enumerate(self.tools) if t[1]==name), None)
        if pos is None:
            return
        ident, _, label, start, assistant = self.tools.pop(pos)
        rc = re.search(r'\[exit (-?\d+)(?:,|\])', result[-160:]) if name=='bash' else None
        bad = interrupted or bool(rc and rc.group(1)!='0')
        status = 'Interrupted' if interrupted else ('Exit '+rc.group(1) if rc else 'Finished')
        content = [{'type':'text','text':'Freehand · '+status}]
        self.emit('tool_execution_end', toolCallId=ident, toolName=label, durationMs=max(0,now()-start),
                  result={'content':content}, isError=bad)
        msg = dict(role='toolResult', toolCallId=ident, toolName=label, content=content, isError=bad, timestamp=now())
        self.message(msg)
        self.emit('turn_end', message=assistant, toolResults=[msg])
        self.emit('turn_start')

    def record(self, ev):
        kind = compat.validate_event(ev, self.session_seen)
        if self.result is not None:
            raise ValueError('Unexpected event after final result.')
        if kind == 'session':
            if bool(self.log.sid) != ev['resumed']:
                raise ValueError('Unexpected Freehand session handshake.')
            self.session_seen = True
            if not self.log.sid or self.log.sid != ev['id']:
                self.log.bind(ev['id'], {})
        elif kind == 'text':
            self.delta(ev['delta'])
        elif kind == 'tool_start':
            self.tool_start(ev['name'], ev.get('args'))
        elif kind == 'tool_end':
            self.tool_end(ev['name'], str(ev.get('result','')))
        elif kind == 'result':
            self.result = ev
            if self.session_seen and isinstance(ev.get('usage'), dict):
                curr = ev['usage']
                self.usage = usage_diff(curr, self.log.usage)
                self.log.bind(self.log.sid, curr)
        # Internal reasoning, retry payloads, and context edits belong to Freehand alone.

    def finish(self, code, error, cancelled):
        result = self.result or {}
        while self.tools:
            self.tool_end(self.tools[0][1], interrupted=True)
        if cancelled or result.get('status')=='interrupted':
            reason, error = 'aborted', 'Freehand stopped.'
        elif error or code != 0 or not self.session_seen or result.get('status') not in ('done','replied'):
            reason = 'error'
            error = error or ('Freehand: ' + str(result.get('summary') or result.get('error_code') or
                                                f'Incomplete response (exit {code}).')[:700])
        else:
            reason = 'stop'
            summary = result.get('summary') or ''
            if summary and not self.text.rstrip().endswith(summary.rstrip()):
                self.delta(summary[len(self.text):] if summary.startswith(self.text) else '\n\n'+summary)
        if reason == 'error':
            diagnostics.log(HOME,'TURN_FAILED')
        elif reason == 'aborted':
            diagnostics.log(HOME,'TURN_ABORTED')
        m = self.close_reply(reason, error)
        self.emit('turn_end', message=m, toolResults=[])
        return reason == 'aborted'


class Bridge:
    def __init__(self, args, command=None):
        self.command = command
        self.readonly = args.restricted
        cfg = read_json(HOME / 'config.json')
        model_id = cfg.get('model')
        if not isinstance(model_id, str) or not model_id or model_id.startswith('-'):
            raise ValueError('Select a model in Freehand first.')
        level = cfg.get('reasoning_effort')
        level = level if level in LEVELS else 'medium'
        self.log = Journal(args, model_id, level)
        self.model = model_info(self.log.model_id)
        if args.model and args.model not in (self.model['id'], 'freehand/'+self.model['id']):
            raise ValueError('Select the Freehand model, not a Pi model.')
        if args.thinking:
            self.set_level(args.thinking)
        self.busy = False
        self.child = self.worker = None
        self.cancel = threading.Event()
        self.write_lock = threading.Lock()
        self.lock = threading.RLock()

    def emit(self, kind, **data):
        raw = line(dict(type=kind, **data))
        with self.write_lock:
            sys.stdout.buffer.write(raw)
            sys.stdout.buffer.flush()

    def response(self, req, data=None, error=None):
        reply = dict(command=req.get('type', ''), success=error is None)
        if 'id' in req:
            reply['id'] = req['id']
        if data is not None:
            reply['data'] = data
        if error is not None:
            reply['error'] = error
        self.emit('response', **reply)

    def state(self):
        return dict(model=self.model, thinkingLevel=self.log.level, isStreaming=self.busy,
                    isCompacting=False, steeringMode='one-at-a-time', followUpMode='one-at-a-time',
                    sessionFile=str(self.log.path), sessionId=self.log.id, autoCompactionEnabled=False,
                    messageCount=len(self.log.messages()), pendingMessageCount=0)

    def set_level(self, level):
        if level not in LEVELS:
            raise ValueError('Unsupported Freehand reasoning level.')
        if level != self.log.level:
            self.log.add('thinking_level_change', thinkingLevel=level)
            self.log.level = level

    def handle(self, req):
        op = req.get('type')
        if op == 'get_state':
            return self.state()
        if op == 'get_available_models':
            return {'models':[self.model]}
        if op == 'get_available_thinking_levels':
            return {'levels':list(LEVELS)}
        if op == 'get_session_stats':
            return self.log.stats()
        if op == 'get_entries':
            return self.log.history(req.get('since'))
        if op == 'get_messages':
            return {'messages':self.log.messages()}
        if op == 'get_commands':
            return {'commands':[]}
        if op == 'abort':
            if self.busy:
                self.cancel.set()
                stop_tree(self.child)
            return None
        if self.busy:
            raise ValueError('Freehand is busy. Wait for completion or stop it before sending another message.')
        if op == 'set_model':
            if (req.get('provider'),req.get('modelId')) != ('freehand',self.model['id']):
                raise ValueError('Only the current Freehand model is available.')
            return self.model
        if op == 'set_thinking_level':
            self.set_level(req.get('level'))
            return None
        if op == 'prompt':
            if self.readonly:
                raise ValueError('Freehand CLI requires an unrestricted, session-backed chat. No task was sent.')
            if req.get('images'):
                raise ValueError('Freehand CLI accepts text only. No task was sent.')
            text = req.get('message')
            if not isinstance(text, str) or not text.strip():
                raise ValueError('A non-empty text message is required.')
            if self.log.sid:
                self.log.check_cwd(self.log.sid)
            # Only a real, permitted turn probes the installed Freehand. No model calls for probes.
            if self.command is None:
                exe, info = compat.preflight(HOME)
                if not info['cached']:
                    diagnostics.log(HOME,'PREFLIGHT_OK')
                command = [str(exe)]
            else:
                command = self.command
            self.cancel.clear()
            self.busy = True
            self.worker = threading.Thread(target=self.run, args=(text, command), name='freehand')
            return {'disposition':'started'}
        raise ValueError('Unsupported RPC operation in the Freehand adapter.')

    def dispatch(self, req):
        with self.lock:
            try:
                data = self.handle(req)
            except (ValueError, KeyError, OSError, TypeError) as err:
                if isinstance(err, compat.Incompatible):
                    diagnostics.log(HOME,err.code)
                self.response(req, error=str(err))
                return
            self.response(req, data)
            if req.get('type') == 'prompt':
                self.worker.start()

    def run(self, text, command):
        run = Run(self)
        p, error, code = None, None, None
        try:
            run.begin(text)
            args = [*command, '-p', '-', '--json', '--model', self.model['id'], '--effort', self.log.level]
            if self.log.sid:
                args += ['--resume', self.log.sid]
            with self.lock:
                if self.cancel.is_set():
                    return
                p = self.child = subprocess.Popen(args, shell=False, env=compat.child_env(HOME), cwd=self.log.cwd,
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0,
                        start_new_session=os.name!='nt')
            # One-way data flow: only this user's current turn, never a concatenated conversation.
            with p.stdin:
                p.stdin.write(text.encode('utf-8'))
            with p.stdout:
                for raw in p.stdout:
                    if self.cancel.is_set():
                        break
                    with self.lock:
                        run.record(json.loads(raw))
            code = p.wait()
        except (OSError, ValueError, KeyError, TypeError) as ex:
            error = 'Freehand transport: ' + str(ex)[:380]
            diagnostics.log(HOME,getattr(ex,'code','TRANSPORT_ERROR'))
        finally:
            if p is not None and p.poll() is None:
                stop_tree(p)
                p.wait()
            with self.lock:
                self.child = None
                self.busy = False
                aborted = run.finish(code, error, self.cancel.is_set())
                self.emit('agent_end', messages=run.turn, willRetry=False)
                self.emit('agent_settled', aborted=aborted)

    def serve(self):
        try:
            for raw in sys.stdin.buffer:
                try:
                    req = json.loads(raw)
                    if not isinstance(req, dict):
                        raise ValueError('Invalid RPC record')
                except ValueError:
                    self.response({'type':'parse'}, error='Invalid JSONL record.')
                    continue
                self.dispatch(req)
        finally:
            with self.lock:
                self.cancel.set()
                stop_tree(self.child)
            if self.worker:
                self.worker.join()
            if self.log.file:
                self.log.file.close()


def main(command=None):
    compat.prepare_process()
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--version', '-v', action='version', version=VERSION)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--mode', choices=['rpc'])
    modes.add_argument('--locate', action='store_true', help='List local CLI candidates without running them')
    modes.add_argument('--set-freehand', type=Path, metavar='ABSOLUTE_EXE', help='Verify and pin a trusted Freehand CLI')
    modes.add_argument('--doctor', action='store_true', help='Read-only diagnostics, no model calls')
    modes.add_argument('--diagnostics', action='store_true', help='Show the latest local status codes')
    modes.add_argument('--deploy-to', type=Path, metavar='ABS_DIR', help='Deploy this trusted release with backup')
    modes.add_argument('--rollback-at', type=Path, metavar='ABS_DIR', help='Restore the previous installation')
    modes.add_argument('--status-at', type=Path, metavar='ABS_DIR', help='Check installed and previous versions')
    parser.add_argument('--check-orca', action='store_true', help='Also query the active Orca model catalog')
    parser.add_argument('--json', action='store_true', help='Machine-readable maintenance result')
    parser.add_argument('--session')
    parser.add_argument('--model')
    parser.add_argument('--provider', choices=['freehand'])
    parser.add_argument('--thinking', choices=LEVELS)
    # Orca attaches Pi extensions and prompts. Treat their values as opaque; never read or load them.
    for flag in ('--extension','--append-system-prompt','--skill','--session-dir','--agent-dir'):
        parser.add_argument(flag, action='append')
    for flag in ('--no-extensions','--no-skills','--no-context-files','--offline','--no-session','--no-mcp'):
        parser.add_argument(flag, action='store_true')
    parser.add_argument('--tools','-t')
    parser.add_argument('--no-tools','-nt', action='store_true')
    parser.add_argument('--no-builtin-tools','-nbt', action='store_true')
    parser.add_argument('--exclude-tools','-xt')
    args = parser.parse_args()
    if args.check_orca and not args.doctor:
        parser.error('--check-orca requires --doctor')
    if not args.mode:
        try:
            if args.doctor:
                info = compat.doctor(HOME, check_orca=args.check_orca)
            elif args.diagnostics:
                info = diagnostics.recent(HOME)
            elif args.deploy_to or args.rollback_at or args.status_at:
                info = releases.manage(args, HOME)
            elif args.locate:
                info = compat.locate(HOME)
            else:
                info = compat.configure(HOME, args.set_freehand)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            info = {'ok':False, 'errors':[getattr(exc, 'code', 'IO_FAILED')]}
        print(json.dumps(info, indent=None if args.json else 2))
        sys.exit(0 if info.get('ok', True) else 1)
    args.restricted = bool(args.no_tools or args.no_builtin_tools or args.no_session or args.no_mcp
                           or args.tools is not None or args.exclude_tools is not None)
    try:
        Bridge(args, command).serve()
    except (ValueError, OSError, KeyError, KeyboardInterrupt) as err:
        sys.exit('Freehand bridge: ' + str(err))


if __name__ == '__main__':
    main()
