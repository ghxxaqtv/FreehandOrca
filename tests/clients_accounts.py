"""Rust host tests: shipping code with no sign-in, then a temporary adapter for two simulated users."""

import argparse
import json
import subprocess
import sys
import shutil
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
from build_windows import freeze
import test_host
from fhbridge import compat


def bundle(root, exe):
    out = root / 'temp-host'
    freeze(root, out, 'FreehandRuntime', ROOT / 'tests/account_fixture.py', single=False)
    target = out / 'FreehandOrca.exe'
    shutil.copy2(exe, target)
    return target


class Accounts(unittest.TestCase):
    def setUp(self):
        local = test_host.HostedTest()
        self.addCleanup(local.doCleanups)
        local.setUp()
        self.lab = local
        self.home = local.home
        self.env = local.env
        self.env['TEST_LOCAL_PORT'] = local.cfg['api_base'].split(':')[-1].split('/')[0]
        compat.save_json(self.home / 'config.json', local.cfg)
        self.registry = self.home / 'orca-bridge/accounts.json'
        self.lab.respond = lambda body: dict(
            status='completed',
            model='test-local',
            id='resp_1',
            usage={'input_tokens': 15, 'output_tokens': 2},
            output=[
                dict(
                    type='message',
                    role='assistant',
                    id='msg_1',
                    content=[{'type': 'output_text', 'text': 'LOCAL_OK'}],
                )
            ],
        )
        self.original = test_host.ENTRY
        self.addCleanup(setattr, test_host, 'ENTRY', self.original)
        test_host.ENTRY = [str(mock)]

    def account(self, *args, exe=None, ok=True):
        result = subprocess.run(
            [exe or mock, 'account', *args, '--json'],
            cwd=self.lab.cwd,
            env=self.env,
            capture_output=True,
            timeout=18,
        )
        self.assertEqual(result.returncode == 0, ok, (result.stdout, result.stderr))
        if ok and args[0] == 'add':
            self.assertIn(b'TEST_BROWSER_PROMPT', result.stderr)
        return json.loads(result.stdout)

    def register(self, name):
        info = self.account('add', name)['accounts'][-1]
        key = compat.read_json(self.registry)['profiles'][-1]['key']
        home = self.home / 'orca-bridge/accounts' / key
        return info['modelId'], home

    def blocked(self, *args):
        result = subprocess.run(
            [release, '--mode', 'rpc', *args],
            cwd=self.lab.cwd,
            env=self.env,
            input=b'',
            capture_output=True,
            timeout=16,
        )
        self.assertNotEqual(result.returncode, 0, result.stdout)

    def test_shipping_binary_rejects_absent_login_without_fallback(self):
        self.assertFalse(self.account('status', exe=release)['accounts'][0]['signedIn'])
        self.assertFalse(self.registry.exists())
        mid, a = self.register('team')
        self.assertEqual(self.account('list', exe=release)['accounts'][-1]['modelId'], mid)
        self.account('use', 'team', exe=release, ok=False)
        self.account('add', '../here', exe=release, ok=False)
        self.account('add', 'TEAM', exe=release, ok=False)
        test_host.ENTRY = [str(release)]
        with self.lab.start('--model', mid) as c:
            self.assertIn('ACCOUNT_LOGIN_REQUIRED', c.ask('prompt', message='dont-send', ok=False))
            self.assertFalse(c.ask('get_messages')['messages'])
        self.assertFalse(self.lab.requests)
        self.assertFalse((a / 'sessions').exists())
        self.assertFalse((self.home / 'sessions').exists())

    def test_two_in_flight_and_resume(self):
        mid, a = self.register('alpha')
        other, b = self.register('测试乙')
        self.assertNotEqual(a, b)
        before = (self.home / 'config.json').read_bytes()
        self.account('use', '测试乙')
        self.account('remove', '测试乙', ok=False)
        barrier = threading.Barrier(2, timeout=7)
        response = self.lab.respond

        def together(body):
            barrier.wait()
            return response(body)

        self.lab.respond = together
        with self.lab.start('--model', mid) as one, self.lab.start() as two:
            one_id = one.ask('get_state')
            two_id = two.ask('get_state')
            self.assertEqual('freehand/' + one_id['model']['id'], mid)
            self.assertEqual('freehand/' + two_id['model']['id'], other)
            self.assertIn('测试乙', two_id['model']['name'])
            self.assertEqual(Path(one_id['sessionFile']).parent, a / 'orca-bridge/sessions')
            self.assertEqual(Path(two_id['sessionFile']).parent, b / 'orca-bridge/sessions')
            one.ask('prompt', message='FIRST_ALPHA')
            two.ask('prompt', message='FIRST_BETA')
            for c in (one, two):
                self.assertIn('LOCAL_OK', str(self.lab.finish(c)[-2]))
            one.ask('set_model', provider='freehand', modelId=other.split('/')[1], ok=False)
            one.ask('prompt', message='WONT_FALL_BACK', ok=False)
        self.assertEqual(before, (self.home / 'config.json').read_bytes())
        self.assertEqual(len(self.lab.requests), 2)
        for req in self.lab.requests:
            self.assertEqual(req['instructions'].count('## Progress updates'), 1)
            bash = next(x for x in req['tools'] if x['name'] == 'bash')
            self.assertIn('description', bash['parameters']['required'])
        self.lab.respond = response
        self.account('use', 'desktop')
        self.account('remove', '测试乙')
        self.blocked('--session', two_id['sessionFile'])
        self.blocked('--session', one_id['sessionFile'], '--model', other)
        self.account('enable', '测试乙')
        for path, mid, home, expected, absent in [
            (one_id['sessionFile'], mid, a, 'FIRST_ALPHA', 'FIRST_BETA'),
            (two_id['sessionFile'], other, b, 'FIRST_BETA', 'FIRST_ALPHA'),
        ]:
            with self.lab.start('--session', path) as c:
                self.assertEqual('freehand/' + c.ask('get_state')['model']['id'], mid)
                self.assertIn('LOCAL_OK', str(c.prompt('again')[-2]))
            rec = self.lab.requests[-1]
            self.assertEqual(rec['model'], 'test-local')
            self.assertIn(expected, str(rec))
            self.assertNotIn(absent, str(rec))
            self.assertEqual(len(list((home / 'sessions').iterdir())), 1)
        self.assertFalse((self.home / 'sessions').exists())
        self.assertNotIn('WONT_FALL_BACK', str(self.lab.requests))

    def test_rpc_select_and_unavailable_account(self):
        mid, a = self.register('alpha')
        self.assertEqual(Path(self.account('sessions', 'alpha')['native']), a / 'sessions')
        with self.lab.start() as c:
            self.assertEqual(len(c.ask('get_available_models')['models']), 2)
            c.ask('set_model', provider='freehand', modelId='acct-not-there', ok=False)
            c.ask('prompt', message='reject', ok=False)
            c.ask('set_model', provider='freehand', modelId=mid.split('/')[1])
            self.assertEqual(Path(c.ask('get_state')['sessionFile']).parent, a / 'orca-bridge/sessions')
            self.assertIn('LOCAL_OK', str(c.prompt('pin-now')[-2]))
            (a / 'mock-user').write_text('CHANGED')
            self.assertIn('ACCOUNT_CHANGED', c.ask('prompt', message='reject', ok=False))
            (a / 'mock-user').unlink()
            self.assertIn('ACCOUNT_LOGIN_REQUIRED', c.ask('prompt', message='reject', ok=False))
            self.account('remove', 'alpha')
            self.assertEqual(len(c.ask('get_available_models')['models']), 1)
            c.ask('prompt', message='reject', ok=False)
        self.assertEqual(len(self.lab.requests), 1)
        self.assertFalse(list((self.home / 'orca-bridge/sessions').glob('*.jsonl')))

    def test_fork_profile_and_permission(self):
        mid, a = self.register('alpha')
        other, b = self.register('beta')
        (self.lab.cwd / 'AGENTS.md').write_text('TEST_TRUST_FROM_BASE')
        with self.lab.start('--model', mid) as c:
            parent = c.ask('get_state')['sessionFile']
            self.assertIn('LOCAL_OK', str(c.prompt('parent-only')[-2]))
        self.assertIn('TEST_TRUST_FROM_BASE', str(self.lab.requests[0]))
        self.account('use', 'beta')
        self.blocked('--fork', parent, '--model', other)
        with self.lab.start('--fork', parent) as c:
            self.assertEqual('freehand/' + c.ask('get_state')['model']['id'], mid)
            self.assertIn('LOCAL_OK', str(c.prompt('child')[-2]))
        self.assertIn('parent-only', str(self.lab.requests[-1]))
        self.assertFalse((b / 'sessions').exists())
        self.lab.cfg['projects'][str(self.lab.cwd)] = 'untrusted'
        with self.lab.start('--session', parent) as c:
            self.assertIn('TRUST_REVOKED', c.ask('prompt', message='blocked', ok=False))
        self.assertEqual(len(self.lab.requests), 2)

    def test_config_and_registry_rejection(self):
        mid, a = self.register('alpha')
        cfg = compat.read_json(a / 'config.json')
        cfg['api_base'] = 'http://127.0.0.1:1'
        compat.save_json(a / 'config.json', cfg)
        with self.lab.start('--model', mid) as c:
            self.assertIn('ACCOUNT_PROVIDER_CHANGED', c.ask('prompt', message='blocked', ok=False))
        registry = compat.read_json(self.registry)
        registry['profiles'][0]['key'] = '../anywhere'
        compat.save_json(self.registry, registry)
        self.blocked('--model', mid)
        self.assertFalse(self.lab.requests)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('exe', type=Path)
    parser.add_argument('--orca', action='store_true')
    args = parser.parse_args()
    release = args.exe.resolve()
    with tempfile.TemporaryDirectory(prefix='account-rpc-') as temp:
        mock = bundle(Path(temp), release)
        result = unittest.main(argv=[sys.argv[0]], verbosity=2, exit=False)
        if not result.result.wasSuccessful():
            sys.exit(1)
        if args.orca:
            import orca_smoke

            orca_smoke.main(mock, accounts=True)
