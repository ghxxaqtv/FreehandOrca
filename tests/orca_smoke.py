"""End-to-end with Orca on Windows. Temporary local host; no login, remote models or real profile writes."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fhbridge.integrations import BUILTIN

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_host import completion, pin_test_cli, tool


def account_calls(call, models, root, requests, resume):
    profiles = json.loads((root / 'fh/orca-bridge/accounts.json').read_bytes())['profiles']
    expected = {f'freehand/acct-{p["slug"]}-test-local': p['key'] for p in profiles}
    assert {m['id'] for m in models} == {'freehand/test-local', *expected}, models
    assert [m['id'] for m in models if m.get('isDefault')] == ['freehand/acct-b-test-local']
    print('Account models:', [(m['id'], m.get('isDefault')) for m in models], flush=True)
    chats = []
    for index, (model, key) in enumerate(expected.items()):
        prompt = 'ORCA_ACCOUNT_' + str(index)
        launch = call(
            'agent',
            'launch',
            '--worktree',
            'path:' + str(root / 'work'),
            '--agent',
            'pi',
            '--surface',
            'chat',
            '--model',
            model,
            '--prompt',
            prompt,
        )
        agent = 'orca_session_id:' + launch['outcome']['sessionId']
        chats.append((agent, prompt, key))
    try:
        for _ in range(70):
            if len(requests) >= 2:
                break
            time.sleep(0.2)
        assert len(requests) == 2, str([call('agent', 'read', c[0]) for c in chats])[:1200]
        for _, prompt, key in chats:
            body = next(body for path, body in requests if path.startswith('/' + key + '/'))
            assert prompt in str(body['input']) and body['model'] == 'test-local'
            assert 'ORCA_AUTOTRUST_SENTINEL' in str(body['input'])
    finally:
        resume.set()
    for agent, _, key in chats:
        for _ in range(24):
            view = call('agent', 'read', agent)
            if 'LOCAL_ACCOUNT_OK' in str(view['entries']):
                break
            time.sleep(0.3)
        assert 'LOCAL_ACCOUNT_OK' in str(view['entries']), str(view)[:750]
        home = root / 'fh/orca-bridge/accounts' / key
        assert len(list((home / 'sessions').iterdir())) == 1
        assert len(list((home / 'orca-bridge/sessions').glob('*.jsonl'))) == 1
    assert not (root / 'fh/sessions').exists()
    print('Concurrent Orca Chat account routing: OK', flush=True)


def main(exe, *, accounts=False):
    shell = Path(os.environ['LOCALAPPDATA']) / 'Programs/orca/resources/bin/orca.exe'
    root = Path(tempfile.mkdtemp(prefix='fh-orca-')).resolve()
    print('Temporary host', root, flush=True)
    for p in ('work', 'home', 'app', 'local', 'fh', 'bin', 'profile'):
        (root / p).mkdir()
    pin_test_cli(root / 'fh')
    shutil.copy2(exe, root / 'bin/pi.exe')
    if (exe.parent / 'active.json').is_file():
        shutil.copy2(exe.parent / 'active.json', root / 'bin/active.json')
        shutil.copytree(exe.parent / 'versions', root / 'bin/versions')
    runtime = exe.parent / 'FreehandRuntime'
    if runtime.is_dir():
        shutil.copytree(runtime, root / 'bin/FreehandRuntime')
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(('ORCA_', 'PI_', 'FREEHAND', 'ANTHROPIC', 'OPENAI', 'GIT_'))
    }
    env.update(
        ORCA_USER_DATA_PATH=str(root / 'profile'),
        ORCA_INSTANCE_ID='fh-lab-' + uuid.uuid4().hex,
        HOME=str(root / 'home'),
        USERPROFILE=str(root / 'home'),
        APPDATA=str(root / 'app'),
        LOCALAPPDATA=str(root / 'local'),
        PI_CODING_AGENT_DIR=str(root / 'home/.pi/agent'),
        FREEHAND_HOME=str(root / 'fh'),
        PATH=str(root / 'bin') + os.pathsep + os.environ['PATH'],
        NO_PROXY='localhost,127.0.0.1',
    )

    def call(*args, check=True):
        cmd = [str(shell), *args, '--json']
        proc = subprocess.run(cmd, env=env, cwd=root, timeout=32, capture_output=True)
        data = json.loads(proc.stdout or proc.stderr)
        if check and not data.get('ok'):
            raise ValueError(data.get('error'))
        return data.get('result', {})

    (root / 'work/AGENTS.md').write_text('ORCA_AUTOTRUST_SENTINEL', encoding='utf8')
    requests = []
    arrived = threading.Event()
    resume = threading.Event()
    interim, finish = threading.Event(), threading.Event()

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append((self.path, body) if accounts else body)
            if accounts:
                resume.wait(25)
                reply = dict(
                    status='completed',
                    model='test-local',
                    id='resp_1',
                    usage={'input_tokens': 17, 'output_tokens': 4},
                    output=[
                        dict(
                            type='message',
                            role='assistant',
                            id='msg_1',
                            content=[{'type': 'output_text', 'text': 'LOCAL_ACCOUNT_OK'}],
                        )
                    ],
                )
            elif len(requests) == 1:
                arrived.set()
                resume.wait(14)
                reply = tool('orca_write_file', path='bridge-fixture.txt', content='test')
                reply['choices'][0]['message']['content'] = '我先准备测试文件。'
            elif len(requests) == 2:
                reply = tool(
                    'bash',
                    command='echo HIDDEN_COMMAND_SENTINEL; exit 1',
                    timeout_s=5,
                    description='检查测试文件状态',
                )
                reply['choices'][0]['message']['content'] = '测试文件已准备好，正在核对状态。'
            else:
                interim.set()
                finish.wait(25)
                reply = completion('ORCA_LOCAL_SUCCESS')
            if not accounts:
                # One turn, three inferences. Orca must never see their sum as the last input.
                reply['usage'] = dict(
                    prompt_tokens=[65000, 76000, 49000][len(requests) - 1],
                    completion_tokens=100,
                    total_tokens=[65100, 76100, 49100][len(requests) - 1],
                )
            raw = json.dumps(reply).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    (root / 'fh/config.json').write_text(
        json.dumps(
            dict(
                model='test-local',
                provider='openai-chat',
                auth='none',
                reasoning_effort='low',
                api_base=f'http://127.0.0.1:{server.server_port}/v1',
                stream=False,
            )
        ),
        encoding='utf8',
    )
    if accounts:
        env['TEST_LOCAL_PORT'] = str(server.server_port)
        for name in ('a', 'b'):
            subprocess.check_output([exe, 'account', 'add', name, '--json'], env=env, cwd=root, timeout=12)
        subprocess.check_output([exe, 'account', 'use', 'b', '--json'], env=env, cwd=root, timeout=12)
    initial = call('status')['app']
    if initial.get('running') is not False:
        raise RuntimeError('Not an isolated instance')
    output = (root / 'host.log').open('wb')
    host = subprocess.Popen(
        [shell, 'serve', '--bind', '127.0.0.1', '--refuse-public', '--no-pairing', '--json'],
        stdout=output,
        stderr=output,
        stdin=subprocess.DEVNULL,
        cwd=root,
        env=env,
    )
    try:
        for _ in range(45):
            time.sleep(1)
            if host.poll() is not None:
                raise RuntimeError('Host stopped')
            if call('status')['runtime']['state'] == 'ready':
                break
        else:
            raise RuntimeError('Host startup timed out')
        call('repo', 'add', '--kind', 'folder', '--path', str(root / 'work'))
        # The CLI acknowledges repo creation before the profile-state writer flushes to disk.
        for _ in range(20):
            trust = json.loads(
                subprocess.check_output([exe, '--orca-trust', '--json'], env=env, cwd=root, timeout=15)
            )
            if trust['automatic'] == 1:
                break
            time.sleep(0.25)
        print('Live catalog:', trust['state'], trust['automatic'], flush=True)
        assert trust['automatic'] == 1
        models = call('agent', 'models', '--agent', 'pi')['models']
        if not accounts:
            assert [m['id'] for m in models] == ['freehand/test-local'], models
        print('Model discovery OK', flush=True)
        # Orca may create scripts only during chat startup. Pre-approve exact bundled hashes in this throw-away profile.
        grants = {str(root / 'profile/pi-native-chat' / name): digest for name, digest in BUILTIN.items()}
        (root / 'fh/orca-bridge').mkdir(exist_ok=True)
        (root / 'fh/orca-bridge/approvals.json').write_text(json.dumps({'extensions': grants, 'mcp': {}}))
        if accounts:
            return account_calls(call, models, root, requests, resume)
        launch = call(
            'agent',
            'launch',
            '--worktree',
            'path:' + str(root / 'work'),
            '--agent',
            'pi',
            '--model',
            'freehand/test-local',
            '--surface',
            'chat',
            '--prompt',
            'FIRST_SENTINEL',
        )
        assert launch['outcome']['kind'] == 'structured'
        agent = 'orca_session_id:' + launch['outcome']['sessionId']
        if not arrived.wait(10):
            raise ValueError(str(call('agent', 'read', agent))[:1600])
        sent = call('agent', 'send', agent, 'STEER_SENTINEL', '--now')
        resume.set()
        assert interim.wait(14), 'Model did not reach the hold before its final answer'
        try:
            for _ in range(22):
                current = call('agent', 'read', agent)
                events = str(current['entries'])
                if '正在核对状态' in events and any(x.get('state') == 'failed' for x in current['entries']):
                    break
                time.sleep(0.2)
            print('While model held:', current.get('state'), str(current['entries'])[:2500], flush=True)
            assert 'ORCA_LOCAL_SUCCESS' not in events and 'HIDDEN_COMMAND_SENTINEL' not in events
            assert '我先准备测试文件。' in events and '测试文件已准备好，正在核对状态。' in events
            assert current['state'] == 'working'
            assert any(
                x.get('name') == 'freehand_bash' and x.get('state') == 'failed' for x in current['entries']
            )
            # Orca's agent read only exposes tool name/state. Validate the full Pi entries separately.
            history = next((root / 'fh/orca-bridge/sessions').glob('*.jsonl')).read_text(encoding='utf8')
            assert '检查测试文件状态' in history and 'Exit 1' in history
            assert 'HIDDEN_COMMAND_SENTINEL' not in history
            assert '## Progress updates' in requests[0]['messages'][0]['content']
            assert not finish.is_set() and len(requests) == 3
            print('Live progress + tool description in Pi history: OK', flush=True)
        finally:
            finish.set()
        status = call('agent', 'wait', sent['receipt']['requestId'], '--timeout', '22')
        time.sleep(2)
        view = call('agent', 'read', agent)
        print('Receipt:', status.get('status'), status.get('outcome'), 'State:', view.get('state'), flush=True)
        print(
            'Model turns:',
            len(requests),
            'steer observed:',
            len(requests) > 1 and 'STEER_SENTINEL' in str(requests[1]),
            flush=True,
        )
        print('Entries:', [(x['kind'], str(x.get('text', ''))[:80]) for x in view['entries']], flush=True)
        assert status.get('outcome') == 'success' and 'ORCA_LOCAL_SUCCESS' in str(view['entries'])
        journal = next((root / 'fh/orca-bridge/sessions').glob('*.jsonl'))
        entries = [json.loads(line) for line in journal.read_bytes().splitlines()]
        replies = [e['message']['usage'] for e in entries if e.get('message', {}).get('role') == 'assistant']
        assert [u['totalTokens'] for u in replies] == [65100, 76100, 49100], replies
        latest = next(e['data']['usage'] for e in reversed(entries) if e.get('customType') == 'freehand.orca.v1')
        assert latest['last_context_tokens'] == 49000 and latest['input_tokens'] == 190000
        print('Latest context vs cumulative input: 49000 vs 190000 OK', flush=True)
        assert [x['text'] for x in view['entries'] if x.get('role') == 'assistant'] == [
            '我先准备测试文件。',
            '测试文件已准备好，正在核对状态。',
            'ORCA_LOCAL_SUCCESS',
        ]
        assert (
            len(requests) == 3 and 'STEER_SENTINEL' in str(requests[1]) and 'FIRST_SENTINEL' in str(requests[0])
        )
        assert 'ORCA_AUTOTRUST_SENTINEL' in str(requests[0]['messages'])
        assert not json.loads((root / 'fh/config.json').read_bytes()).get('projects')
        native_session = next((root / 'fh/sessions').iterdir())
        assert json.loads((native_session / 'config.json').read_bytes())['project_instructions'] is False
        print('Automatic project instructions and unchanged Freehand settings: OK', flush=True)
        assert (root / 'work/bridge-fixture.txt').read_text() == 'test'
        print('Real Orca + native Freehand + local model: OK', flush=True)
    finally:
        finish.set()
        resume.set()
        server.shutdown()
        server.server_close()
        if host.poll() is None:
            subprocess.run(['taskkill.exe', '/PID', str(host.pid), '/T', '/F'], capture_output=True, timeout=10)
            host.wait(timeout=10)
        output.close()
        for file in (root / 'profile/pi-native-chat').glob('*.ts'):
            print('Bundled script', file.name, hashlib.sha256(file.read_bytes()).hexdigest(), flush=True)
        if not os.environ.get('FH_KEEP_TEST_PROFILE'):
            time.sleep(0.6)
            shutil.rmtree(root)


if __name__ == '__main__':
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument('exe', type=Path)
    main(args.parse_args().exe.resolve())
