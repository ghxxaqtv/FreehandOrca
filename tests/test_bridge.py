"""Black box tests; no network, no Pi executable and no real Freehand account."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
from queue import Queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ENTRY = Path(__file__).with_name('offline_bridge.py').resolve()


class Client:
    def __init__(self, p):
        self.p = p
        self.out = Queue()

        def read():
            for line in p.stdout:
                self.out.put(json.loads(line))
            self.out.put(None)

        threading.Thread(target=read, daemon=True).start()

    def send(self, op, **payload):
        self.p.stdin.write((json.dumps(dict(type=op, id='req-' + op, **payload)) + '\n').encode())
        self.p.stdin.flush()

    def next(self):
        row = self.out.get(timeout=10)
        if row is None:
            raise AssertionError('Unexpected EOF: ' + self.p.stderr.read().decode())
        return row

    def ask(self, op, ok=True, **payload):
        self.send(op, **payload)
        row = self.next()
        assert (row['type'], row['id'], row['command'], row['success']) == ('response', 'req-' + op, op, ok), row
        return row.get('data', row.get('error'))

    def prompt(self, text):
        self.ask('prompt', message=text)
        result = []
        while not result or result[-1]['type'] != 'agent_settled':
            result.append(self.next())
        return result


class BridgeTests(unittest.TestCase):
    def setUp(self):
        space = tempfile.TemporaryDirectory(prefix='bridge-临时 ')
        self.addCleanup(space.cleanup)
        self.root = Path(space.name)
        self.work = self.root / '中文 work'
        self.work.mkdir()
        self.home = self.root / 'home'
        self.home.mkdir()
        (self.home / 'config.json').write_text('{"model":"fixture-model", "reasoning_effort":"low"}')
        (self.root / 'must-not-load.py').write_text('raise RuntimeError("loaded an extension")')

    def command(self, *args, folder=None):
        return dict(
            args=[sys.executable, '-I', '-B', str(ENTRY), '--mode', 'rpc', *args],
            cwd=folder or self.work,
            env=dict(
                os.environ,
                FREEHAND_HOME=str(self.home),
                PI_SECRET_TEST='NO',
                ORCA_PI_PREFILL='NO',
                FREEHAND_SESSION='NO',
            ),
        )

    @contextmanager
    def start(self, *args):
        with subprocess.Popen(
            **self.command(*args), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as p:
            try:
                yield Client(p)
            finally:
                p.stdin.close()
                p.wait(10)
                self.assertEqual(p.returncode, 0, p.stderr.read())

    def test_discovery_is_inert(self):
        with self.start('--no-session', '--no-mcp', '--no-tools') as c:
            self.assertEqual(c.ask('get_available_models')['models'][0]['provider'], 'freehand')
            self.assertEqual(c.ask('get_entries'), dict(entries=[], leafId=None))
            c.ask('prompt', ok=False, message='do not run')
        self.assertEqual([p.name for p in self.home.iterdir()], ['config.json'])

    def test_legacy_multi_call_history_is_not_a_context_estimate(self):
        with self.start() as c:
            path = Path(c.ask('get_state')['sessionFile'])
            c.prompt('synthetic-only')
        entries = [json.loads(r) for r in path.read_bytes().splitlines()]
        binding = next(e['data'] for e in reversed(entries) if e.get('customType') == 'freehand.orca.v1')
        binding['usage'] = dict(
            input_tokens=480000, cached_tokens=400000, cache_write_tokens=3000, output_tokens=1000, model_calls=8
        )
        entries[-1]['message']['usage'].update(
            input=77000, cacheRead=400000, cacheWrite=3000, output=1000, totalTokens=481000
        )
        raw = b''.join(json.dumps(e).encode() + b'\n' for e in entries)
        path.write_bytes(raw)
        state = self.home / 'sessions' / binding['id'] / '.state'
        state.mkdir()
        for tokens in (None, 12345):
            if tokens:
                (state / 'meta.json').write_text(json.dumps({'last_context_tokens': tokens}))
            with self.start('--session', str(path)) as c:
                stats = c.ask('get_session_stats')
                self.assertEqual(stats['tokens']['total'], 481000)
                self.assertEqual(stats['contextUsage']['tokens'], tokens)
                self.assertEqual(c.ask('get_messages')['messages'][-1]['usage']['totalTokens'], 0)
                self.assertEqual(c.ask('get_entries')['entries'][-1]['message']['usage']['totalTokens'], 0)
            self.assertEqual(path.read_bytes(), raw)

    def test_real_restart_and_continuity(self):
        text = '中文\u2028 with "quotes"\n$(echo nope) & C:\\x'
        with self.start(
            '--skill',
            'ignored',
            '--append-system-prompt',
            'NEVER FORWARD',
            '--extension',
            str(self.root / 'must-not-load.py'),
        ) as c:
            path = c.ask('get_state')['sessionFile']
            c.ask('set_thinking_level', level='xhigh')
            out = c.prompt(text)
            self.assertEqual(
                ''.join(
                    e['assistantMessageEvent'].get('delta', '') for e in out if e['type'] == 'message_update'
                ),
                'BRIDGE_1_OK',
            )
            leaf = c.ask('get_entries')['leafId']
        with self.start('--session', path) as c:
            self.assertEqual(c.ask('get_state')['thinkingLevel'], 'xhigh')
            out = c.prompt('summary-only')
            self.assertEqual(out[-2]['messages'][-1]['content'][0]['text'], 'BRIDGE_2_OK')
            self.assertEqual(out[-2]['messages'][-1]['usage']['totalTokens'], 12)
            self.assertEqual(c.ask('get_session_stats')['tokens']['total'], 24)
            self.assertEqual(c.ask('get_entries', since=leaf)['entries'][0]['parentId'], leaf)
            c.ask('get_entries', since='missing', ok=False)
        logs = list((self.home / 'sessions').glob('*/inputs.jsonl'))
        self.assertEqual(len(logs), 1)
        a, b = [json.loads(l) for l in logs[0].read_bytes().splitlines()]
        self.assertEqual([a['text'], b['text']], [text, 'summary-only'])
        self.assertNotIn('--resume', a['args'])
        self.assertEqual(b['args'][-2:], ['--resume', logs[0].parent.name])
        self.assertNotIn('NEVER FORWARD', str(a))

    def test_full_isolation(self):
        with self.start() as a, self.start() as b:
            a.prompt('first')
            out = b.prompt('second')
            self.assertEqual(out[-2]['messages'][-1]['content'][0]['text'], 'BRIDGE_1_OK')
            path = a.ask('get_state')['sessionFile']
            again = subprocess.run(**self.command('--session', path), input=b'', capture_output=True, timeout=10)
            self.assertNotEqual(again.returncode, 0)
        other = subprocess.run(
            **self.command('--session', path, folder=self.root), input=b'', capture_output=True, timeout=10
        )
        self.assertNotEqual(other.returncode, 0)
        self.assertEqual(len(list((self.home / 'sessions').iterdir())), 2)

    def test_original_pi_and_restricted_launch_are_not_opened(self):
        foreign = self.root / 'pi.jsonl'
        foreign.write_text('do not touch')
        fail = subprocess.run(
            **self.command('--session', str(foreign)), input=b'', capture_output=True, timeout=10
        )
        self.assertNotEqual(fail.returncode, 0)
        self.assertEqual(foreign.read_text(), 'do not touch')
        with self.start('--tools=read,find') as c:
            c.ask('prompt', message='no', ok=False)
        with self.start() as c:
            c.ask('set_model', provider='other', modelId='random', ok=False)
            c.ask('prompt', message='image', images=[{'data': '...'}], ok=False)
            c.ask('bash', command='echo no', ok=False)
        self.assertFalse((self.home / 'sessions').exists())

    def test_tools_not_reexecuted_or_duplicated(self):
        with self.start() as c:
            out = c.prompt('tool')
            self.assertNotIn('NOT_FOR_MIRROR', str(out))
            self.assertNotIn('HIDDEN_DATA', str(out))
            start, end = [e for e in out if e['type'].startswith('tool_execution')]
            self.assertEqual(start['toolCallId'], end['toolCallId'])
            self.assertFalse(end['isError'])
            self.assertEqual(c.ask('get_session_stats')['toolResults'], 1)

    def test_error_and_incomplete_stream(self):
        with self.start() as c:
            for text in ('fail', 'broken'):
                result = c.prompt(text)
                self.assertEqual(result[-2]['messages'][-1]['stopReason'], 'error')
                self.assertFalse(c.ask('get_state')['isStreaming'])

    def test_unknown_schema_fails_without_replay(self):
        with self.start() as c:
            out = c.prompt('future-schema')
            self.assertIn('UNSUPPORTED_SCHEMA', out[-2]['messages'][-1]['errorMessage'])
            self.assertNotIn('BRIDGE_1_OK', str(out))
            self.assertFalse(out[-2]['willRetry'])
        logs = list((self.home / 'sessions').glob('*/inputs.jsonl'))
        self.assertEqual(len(logs), 1)
        self.assertEqual(len(logs[0].read_bytes().splitlines()), 1)

    def test_abort(self):
        with self.start() as c:
            c.ask('prompt', message='pause')
            for _ in range(4):
                c.next()
            for _ in range(100):
                if list((self.home / 'sessions').glob('*/inputs.jsonl')):
                    break
                time.sleep(0.02)
            c.ask('abort')
            while (ev := c.next())['type'] != 'agent_settled':
                pass
            self.assertTrue(ev['aborted'])
            self.assertFalse(c.ask('get_state')['isStreaming'])


if __name__ == '__main__':
    unittest.main()
