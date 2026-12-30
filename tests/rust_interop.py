"""Two-way journal and lock compatibility on a loopback provider. No real account."""

from pathlib import Path
import argparse
import json
import os
import subprocess
import sys
import threading
import unittest
from contextlib import contextmanager

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_host
from rust_slot import raw_binary


class TwoWay(unittest.TestCase):
    def setUp(self):
        local = test_host.HostedTest()
        self.addCleanup(local.doCleanups)
        local.setUp()
        self.local = local

    @contextmanager
    def chat(self, exe, *args):
        old = test_host.ENTRY
        try:
            test_host.ENTRY = [str(exe)]
            with self.local.start(*args) as c:
                yield c
        finally:
            test_host.ENTRY = old

    def blocked(self, exe, path, cwd):
        proc = subprocess.run(
            [exe, '--mode', 'rpc', '--session', path],
            cwd=cwd,
            env=self.local.env,
            input=b'',
            capture_output=True,
            timeout=12,
        )
        self.assertNotEqual(proc.returncode, 0)

    def test_resume_both_ways_without_replaying(self):
        path = None
        leaf = None
        for i, (exe, other) in enumerate([(stable, rust), (rust, stable), (stable, rust)]):
            args = [] if not path else ['--session', path]
            with self.chat(exe, *args) as c:
                state = c.ask('get_state')
                path = state['sessionFile']
                if not i:
                    c.ask('set_thinking_level', level='high')
                else:
                    self.assertEqual(state['thinkingLevel'], 'high')
                    self.assertEqual(c.ask('get_entries')['leafId'], leaf)
                self.blocked(other, path, self.local.cwd)
                result = c.prompt(f'第{i + 1}轮\n"中文" – 🐳')[-2]
                self.assertEqual(result['messages'][-1]['stopReason'], 'stop', result)
                self.assertEqual(c.ask('get_session_stats')['userMessages'], i + 1)
                leaf = c.ask('get_entries')['leafId']
                self.assertEqual(len(self.local.requests), i + 1)
                body = str(self.local.requests[-1]['messages'])
                if exe == rust:
                    self.assertEqual(
                        self.local.requests[-1]['messages'][0]['content'].count('## Progress updates'), 1
                    )
                for j in range(i + 1):
                    self.assertEqual(body.count(f'第{j + 1}轮'), 1)
        self.assertEqual(len(list((self.local.home / 'sessions').iterdir())), 1)
        self.blocked(rust, path, self.local.home)

    @contextmanager
    def during_answer(self):
        arrived, release = threading.Event(), threading.Event()

        def respond(_):
            if len(self.local.requests) == 1:
                arrived.set()
                release.wait(7)
            return test_host.completion('ANSWER')

        self.local.respond = respond
        with self.chat(rust) as client:
            try:
                client.ask('prompt', message='first')
                self.assertTrue(arrived.wait(8))
                for _ in range(4):
                    client.next()
                yield client
            finally:
                release.set()
            self.local.finish(client)

    def test_revoke_before_live_delivery(self):
        with self.during_answer() as c:
            self.local.cfg['projects'][str(self.local.cwd)] = 'untrusted'
            test_host.compat.save_json(self.local.home / 'config.json', self.local.cfg)
            self.assertIn('TRUST_REVOKED', c.ask('steer', message='DO_NOT_SEND', ok=False))
            self.assertEqual(c.ask('get_state')['pendingMessageCount'], 0)
        self.assertEqual(len(self.local.requests), 1)
        self.assertNotIn('DO_NOT_SEND', str(self.local.requests))

    def test_undelivered_steer_becomes_one_followup(self):
        # With no tool calls, the first response ends before another model invocation.
        with self.during_answer() as c:
            c.ask('steer', message='TAKE_ONCE')
            c.ask('follow_up', message='CLEAR_ME')
            self.assertEqual(c.ask('clear_queue'), {'steer': [], 'followUp': ['CLEAR_ME']})
        self.assertEqual(len(self.local.requests), 2)
        self.assertEqual(str(self.local.requests).count('TAKE_ONCE'), 1)
        self.assertNotIn('CLEAR_ME', str(self.local.requests))

    def test_read_only_discovery_has_no_python_dependency(self):
        # Probe with just model metadata; do not rely on the integration fixture's CLI pin.
        tmp = self.local.home / 'discovery-only'
        tmp.mkdir()
        (tmp / 'config.json').write_text(json.dumps({'model': 'unused'}))
        copy = self.local.cwd / 'probe.exe'
        copy.write_bytes(raw_binary(rust).read_bytes())
        ops = [
            dict(type='get_available_models'),
            dict(type='prompt', message='NOT SENT'),
            dict(type='get_entries'),
        ]
        data = b'not-json\n' + b''.join(json.dumps(x).encode() + b'\n' for x in ops)
        env = dict(
            self.local.env,
            FREEHAND_HOME=str(tmp),
            PATH=os.environ['SystemRoot'],
            PYTHONHOME='missing',
            PYTHONPATH='missing',
        )
        result = subprocess.run(
            [copy, '--mode', 'rpc', '--no-session', '--no-tools'],
            input=data,
            capture_output=True,
            cwd=self.local.cwd,
            env=env,
            check=True,
            timeout=8,
        )
        out = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual([e['success'] for e in out], [False, True, False, True])
        self.assertEqual(out[1]['data']['models'][0]['id'], 'unused')
        self.assertEqual(list(tmp.iterdir()), [tmp / 'config.json'])
        self.assertFalse(self.local.requests)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stable', type=Path)
    parser.add_argument('rust', type=Path)
    args = parser.parse_args()
    stable, rust = args.stable.resolve(), args.rust.resolve()
    unittest.main(argv=[sys.argv[0]], verbosity=2)
