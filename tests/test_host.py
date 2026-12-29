"""Integration against installed Freehand and an isolated loopback provider, no model credentials."""

from contextlib import contextmanager
import json
import os
import sys
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import subprocess
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fhbridge import compat
from test_bridge import Client

BASE = Path(__file__).resolve().parents[1]
BINARY = os.environ.get('BRIDGE_TEST_EXE')
ENTRY = [str(Path(BINARY).resolve())] if BINARY else [sys.executable, '-I', '-B', str(BASE / 'freehand_pi.py')]
PNG = {
    'type': 'image',
    'mimeType': 'image/png',
    'data': 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=',
}


def completion(text):
    return {
        'choices': [{'message': {'role': 'assistant', 'content': text}, 'finish_reason': 'stop'}],
        'usage': {'prompt_tokens': 19, 'completion_tokens': 3, 'total_tokens': 22},
    }


def tool(name, **args):
    msg = completion('')
    msg['choices'][0].update(finish_reason='tool_calls')
    msg['choices'][0]['message']['tool_calls'] = [
        {'id': 'call_123', 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(args)}}
    ]
    return msg


@unittest.skipUnless(compat.DEFAULT.is_file(), 'requires installed Freehand 0.2.1')
class HostedTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cwd = root / 'work'
        self.cwd.mkdir()
        self.home = root / 'home'
        self.home.mkdir()
        self.requests = []
        self.respond = lambda _: completion('LOCAL_OK')
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                owner.requests.append(body)
                reply = owner.respond(body)
                raw = json.dumps(reply).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                try:
                    self.wfile.write(raw)
                except OSError:
                    pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.cfg = dict(
            model='test-local',
            provider='openai-chat',
            auth='none',
            stream=False,
            api_base=f'http://127.0.0.1:{server.server_port}/v1',
            reasoning_effort='low',
            projects={str(self.cwd): 'trusted'},
        )
        self.env = {
            k: v
            for k, v in os.environ.items()
            if not k.upper().startswith(('FREEHAND', 'OPENAI', 'ANTHROPIC', 'PI_', 'ORCA_', 'GIT_'))
        }
        self.env.update(
            FREEHAND_HOME=str(self.home),
            PI_CODING_AGENT_DIR=str(self.home / 'pi'),
            NO_PROXY='127.0.0.1,localhost',
            FH_BRIDGE_TEST_TRACE='1',
            PYTHONUTF8='1',
        )

    @contextmanager
    def start(self, *args, cwd=None):
        compat.save_json(self.home / 'config.json', self.cfg)
        with subprocess.Popen(
            [*ENTRY, '--mode', 'rpc', *args],
            cwd=cwd or self.cwd,
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        ) as p:
            try:
                yield Client(p)
            finally:
                p.stdin.close()
                try:
                    p.wait(timeout=17)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
                self.assertEqual(p.returncode, 0)

    def finish(self, c):
        out = []
        while not out or out[-1]['type'] != 'agent_settled':
            out.append(c.next())
        return out

    def test_prompt_image_and_resume(self):
        prompt = self.home / 'instructions.md'
        prompt.write_text('ORCA_SENTINEL')
        skill = self.home / 'skills' / 'example'
        skill.mkdir(parents=True)
        (skill / 'SKILL.md').write_text('# A\nSKILL_SENTINEL')
        with self.start('--append-system-prompt', str(prompt), '--skill', str(skill.parent)) as c:
            sid = c.ask('get_state')['sessionFile']
            c.ask('prompt', message='test-one', images=[PNG])
            result = self.finish(c)
            self.assertIn('LOCAL_OK', str(result[-2])[:1200])
        body = self.requests[0]['messages']
        self.assertEqual(body[0]['role'], 'system')
        for value in ['ORCA_SENTINEL', 'SKILL_SENTINEL']:
            self.assertIn(value, body[0]['content'])
        self.assertIn('data:image/png;base64,' + PNG['data'], str(body[-1]))
        with self.start('--session', sid, '--append-system-prompt', 'NEW_POLICY') as c:
            self.assertIn('LOCAL_OK', str(c.prompt('test-two')[-2]))
        second = self.requests[-1]['messages']
        self.assertIn('NEW_POLICY', str(second[0]))
        self.assertNotIn('ORCA_SENTINEL', str(second[0]))
        self.assertIn('test-one', str(second))
        self.assertEqual(len(list((self.home / 'sessions').iterdir())), 1)

    def manage(self, *args):
        checked = subprocess.run(
            [*ENTRY, *args, '--json'], cwd=self.cwd, env=self.env, capture_output=True, timeout=15
        )
        self.assertEqual(checked.returncode, 0, checked.stdout)
        return json.loads(checked.stdout)

    def test_plugin_authorization_and_tool(self):
        plugin = self.home / 'approved.ts'
        plugin.write_text(
            """export default function (pi: any) {
          pi.on('before_agent_start',async(event:any)=>({systemPrompt:event.systemPrompt+'\\nPLUGIN_ACTIVE'}));
          pi.on('session_shutdown',(_event:any,ctx:any)=>ctx.ui.notify('EXTENSION_END'));
          pi.registerTool({name:'probe_tool',label:'Probe',description:'Local test',
            parameters:{type:'object',properties:{},additionalProperties:false},
            async execute(){return {content:[{type:'text',text:'EXTENSION_CALLED'}]}}});
        }""",
            encoding='utf8',
        )
        with self.start('--extension', str(plugin)) as c:
            self.assertIn('EXTENSION_APPROVAL_REQUIRED', c.ask('prompt', message='hello', ok=False))
        self.assertEqual(len(self.requests), 0)
        self.manage('--approve-extension', str(plugin))
        self.respond = lambda _: tool('probe_tool') if len(self.requests) == 1 else completion('DONE')
        with self.start('--extension', str(plugin)) as c:
            msg = c.prompt('invoke')
            self.assertIn('DONE', str(msg[-2]))
            self.assertEqual(msg[-2]['messages'][-1]['stopReason'], 'stop')
            self.assertIn('EXTENSION_END', str(msg))
        self.assertIn('PLUGIN_ACTIVE', self.requests[0]['messages'][0]['content'])
        self.assertIn('EXTENSION_CALLED', str(self.requests[1]['messages']))
        plugin.write_text('throw Error("must not run")')
        with self.start('--extension', str(plugin)) as c:
            self.assertIn('EXTENSION_APPROVAL_REQUIRED', c.ask('prompt', message='hello', ok=False))
        self.manage('--revoke', str(plugin))
        self.assertEqual(self.manage('--approvals')['extensions'], [])

    def test_local_pi_mcp(self):
        script = self.home / 'probe.py'
        script.write_text(
            """import sys,json
for raw in sys.stdin:
    msg=json.loads(raw)
    if 'id' not in msg:continue
    result={'initialize':{'protocolVersion':'2025-06-18','capabilities':{'tools':{}},'serverInfo':{'name':'probe','version':'1'}},
            'tools/list':{'tools':[{'name':'ping','description':'Probe','inputSchema':{'type':'object','properties':{}}}]},
            'tools/call':{'content':[{'type':'text','text':'MCP_OK'}]}}[msg['method']]
    print(json.dumps(dict(jsonrpc='2.0',id=msg['id'],result=result)),flush=True)
""",
            encoding='utf8',
        )
        file = self.home / 'pi/mcp.json'
        spec = {'command': str(Path(sys.executable).resolve()), 'args': ['-I', '-B', str(script)]}
        compat.save_json(file, dict(mcpServers={'fixture': spec}))
        self.manage('--approve-mcp', str(file), '--server', 'fixture')
        self.respond = lambda _: tool('mcp__fixture__ping') if len(self.requests) == 1 else completion('DONE')
        with self.start() as c:
            out = c.prompt('check')
            self.assertIn('DONE', str(out[-2]))
        self.assertIn('MCP_OK', str(self.requests[1]['messages']))
        with self.start('--no-mcp') as c:
            c.prompt('disabled')
        self.assertNotIn('mcp__', str(self.requests[-1]['tools']))
        spec['args'].append('changed')
        compat.save_json(file, dict(mcpServers={'fixture': spec}))
        with self.start() as c:
            c.prompt('unapproved')
        self.assertNotIn('mcp__', str(self.requests[-1]['tools']))

    def test_steer_and_followup(self):
        arrived, release = threading.Event(), threading.Event()

        def respond(_):
            if len(self.requests) == 1:
                arrived.set()
                release.wait(6)
                return tool('orca_write_file', path='owned.txt', content='by bridge')
            return completion('DONE')

        self.respond = respond
        with self.start() as c:
            c.ask('prompt', message='first')
            self.assertTrue(arrived.wait(8))
            for _ in range(4):
                c.next()
            self.assertEqual(
                c.ask('prompt', message='STEER_NOW', streamingBehavior='steer')['disposition'], 'queued'
            )
            self.assertEqual(c.ask('follow_up', message='LATER')['disposition'], 'queued')
            release.set()
            events = self.finish(c)
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(str(self.requests[1]).count('STEER_NOW'), 1)
        self.assertIn('STEER_NOW', str(self.requests[1]))
        self.assertNotIn('LATER', str(self.requests[1]))
        self.assertIn('LATER', str(self.requests[2]))
        self.assertEqual((self.cwd / 'owned.txt').read_text(), 'by bridge')
        self.assertEqual(
            sum(1 for e in events if e['type'] == 'message_end' and e['message']['role'] == 'user'), 2
        )

    def test_cancel_with_and_without_conflict(self):
        path = self.cwd / 'owned.txt'
        for conflict in [False, True]:
            self.requests.clear()
            arrived, release = threading.Event(), threading.Event()

            def respond(_, arrived=arrived, release=release):
                if len(self.requests) == 1:
                    return tool('orca_write_file', path='owned.txt', content='new')
                arrived.set()
                release.wait(6)
                return completion('late')

            self.respond = respond
            path.write_bytes(b'preexisting edits')
            with self.start() as c:
                c.ask('prompt', message='edit')
                self.assertTrue(arrived.wait(9))
                self.assertEqual(path.read_bytes(), b'new')
                if conflict:
                    path.write_bytes(b'my edits')
                c.send('abort')
                events = self.finish(c)
                release.set()
                self.assertTrue(events[-1]['aborted'])
                self.assertIn('owned.txt', str(events[-2]))
            self.assertEqual(path.read_bytes(), b'my edits' if conflict else b'preexisting edits')

    def test_child_trust_and_fork(self):
        def git(*args):
            subprocess.run(['git', '-C', str(self.cwd), *args], capture_output=True, check=True, env=self.env)

        git('init', '-q')
        git('config', 'user.name', 'test')
        git('config', 'user.email', 'test@example.invalid')
        (self.cwd / 'AGENTS.md').write_text('ROOT_CONSTRAINT')
        git('add', 'AGENTS.md')
        git('commit', '-qm', 'root')
        child = self.cwd.parent / 'child'
        git('worktree', 'add', '--detach', str(child))
        (child / 'AGENTS.md').write_text('CHILD_CONSTRAINT')
        skill = child / '.agents' / 'skills' / 'probe'
        skill.mkdir(parents=True)
        (skill / 'SKILL.md').write_text('---\nname: probe\ndescription: TEST_LOCAL_SKILL\n---\nTask')
        with self.start() as c:
            parent = c.ask('get_state')['sessionFile']
            c.prompt('ROOT_CHAT')
        prev = Path(parent).read_bytes()
        with self.start('--fork', parent, cwd=child) as c:
            branch = c.ask('get_state')['sessionFile']
            out = c.prompt('CHILD_CHAT')
            self.assertIn('LOCAL_OK', str(out[-2]))
        self.assertNotEqual(parent, branch)
        self.assertEqual(Path(parent).read_bytes(), prev)
        self.assertEqual(len(list((self.home / 'sessions').iterdir())), 2)
        msg = str(self.requests[-1]['messages'])
        for t in ['CHILD_CONSTRAINT', 'ROOT_CHAT', 'CHILD_CHAT', 'TEST_LOCAL_SKILL']:
            self.assertIn(t, msg)
        self.assertNotIn('ROOT_CONSTRAINT', msg)
        self.assertNotIn(str(child), compat.read_json(self.home / 'config.json')['projects'])
        self.cfg['projects'][str(child)] = 'untrusted'
        with self.start(cwd=child) as c:
            c.prompt('UNTRUSTED')
        self.assertNotIn('CHILD_CONSTRAINT', str(self.requests[-1]))
        self.assertNotIn('TEST_LOCAL_SKILL', str(self.requests[-1]))

    def test_responses_backend_image_and_instructions(self):
        self.cfg['provider'] = 'openai-responses'
        self.respond = lambda _: dict(
            status='completed',
            model='test-local',
            id='resp_1',
            usage={'input_tokens': 17, 'output_tokens': 4},
            output=[
                dict(
                    type='message',
                    role='assistant',
                    id='msg_1',
                    content=[{'type': 'output_text', 'text': 'RESPONSE_OK'}],
                )
            ],
        )
        with self.start('--append-system-prompt', 'CONSTRAINT_FROM_ORCA') as c:
            c.ask('prompt', images=[PNG], message='')
            self.assertIn('RESPONSE_OK', str(self.finish(c)[-2]))
        self.assertIn('CONSTRAINT_FROM_ORCA', self.requests[0]['instructions'])
        self.assertIn('input_image', str(self.requests[0]['input']))
        self.assertIn(PNG['data'], str(self.requests[0]['input']))

    def test_standalone_file_fork_rejected(self):
        other = self.cwd.parent / 'other'
        other.mkdir()
        self.cfg['projects'][str(other)] = 'trusted'
        with self.start() as c:
            parent = c.ask('get_state')['sessionFile']
            c.prompt('secret-personal-history')
        p = subprocess.run(
            [*ENTRY, '--mode', 'rpc', '--fork', parent],
            env=self.env,
            cwd=other,
            input=b'',
            capture_output=True,
            timeout=12,
        )
        self.assertNotEqual(p.returncode, 0)
        self.assertNotIn(b'secret-personal-history', p.stderr)
        self.assertEqual(len(self.requests), 1)

    def test_malformed_images_are_rejected_before_sending(self):
        with self.start() as c:
            c.ask('prompt', ok=False, message='invalid', images=[dict(PNG, mimeType='image/jpeg')])
            c.ask('prompt', ok=False, message='invalid', images=[PNG] * 9)
        self.assertFalse(self.requests)

    def test_orca_dynamic_scope_and_revocation_on_live_worker(self):
        from test_orca_trust import profile

        base = self.home / 'orca'
        self.env['ORCA_USER_DATA_PATH'] = str(base)
        self.cfg['projects'] = {}
        row = {'kind': 'folder', 'path': str(self.cwd)}
        (self.cwd / 'AGENTS.md').write_text('ORCA_PROJECT_SENTINEL')
        profile(base, [])
        with self.start() as c:
            path = c.ask('get_state')['sessionFile']
            self.assertIn('LOCAL_OK', str(c.prompt('unregistered')[-2]))
            self.assertNotIn('ORCA_PROJECT_SENTINEL', str(self.requests[-1]['messages']))
            profile(base, [row])
            self.assertIn('LOCAL_OK', str(c.prompt('first')[-2]))
            self.assertIn('ORCA_PROJECT_SENTINEL', str(self.requests[-1]['messages']))
            session = next((self.home / 'sessions').iterdir())
            self.assertIs(compat.read_json(session / 'config.json')['project_instructions'], False)
            self.assertTrue((session / 'orca-context.json').is_file())
            self.assertIn('LOCAL_OK', str(c.prompt('ordinary followup')[-2]))
            self.assertEqual(str(self.requests[-1]['messages']).count('ORCA_PROJECT_SENTINEL'), 1)
            profile(base, [])
            self.assertIn('TRUST_REVOKED', c.ask('prompt', message='must not send', ok=False))
        with self.start('--session', path) as c:
            self.assertIn('TRUST_REVOKED', c.ask('prompt', message='still denied', ok=False))
        self.assertEqual(len(self.requests), 3)
        with self.start() as c:
            c.prompt('new after removal')
        self.assertNotIn('ORCA_PROJECT_SENTINEL', str(self.requests[-1]['messages']))
        profile(base, [row])
        with self.start('--no-context-files') as c:
            c.prompt('without context')
        self.assertNotIn('ORCA_PROJECT_SENTINEL', str(self.requests[-1]['messages']))
        self.assertEqual(compat.read_json(self.home / 'config.json')['projects'], {})
