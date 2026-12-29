"""Operational tests for an isolated copy of the router. No network, repository or provider access."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

STABLE = 'v1.5.0'
RUST = 'v2.0.0-alpha.1'
NAME = 'FreehandOrca.exe'


class ManagerTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / '测试 安装'
        shutil.copytree(package, self.root)
        self.exe = self.root / NAME
        self.index = self.root / 'active.json'
        self.home = self.base / 'fh'
        self.home.mkdir()
        self.env = dict(os.environ, FREEHAND_HOME=str(self.home))
        (self.home / 'config.json').write_text('{"model":"fixture"}')

    def invoke(self, *args, ok=True):
        p = subprocess.run([self.exe, *args], env=self.env, cwd=self.base, capture_output=True, timeout=50)
        self.assertEqual(p.returncode == 0, ok, p.stderr.decode(errors='replace'))
        return p.stdout.strip() if ok else p.stderr

    def command(self, *args):
        return json.loads(self.invoke(*args, '--json'))

    def test_switch_while_idle_rpc_is_open(self):
        with subprocess.Popen(
            [self.exe, '--mode', 'rpc', '--no-session'],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            env=self.env,
            cwd=self.base,
        ) as p:

            def rpc():
                p.stdin.write(b'{"type":"get_state"}\n')
                p.stdin.flush()
                return json.loads(p.stdout.readline())['data']['sessionId']

            sid = rpc()
            self.assertEqual(self.command('versions')['active'], RUST)
            self.assertEqual(self.command('rollback')['active'], STABLE)
            self.assertEqual(self.invoke('--version'), b'1.5.0')
            self.assertEqual(sid, rpc())
            self.assertEqual(self.command('use', RUST)['previous'], STABLE)
            self.assertEqual(self.invoke('--version'), RUST[1:].encode())
            self.assertEqual(self.command('use', RUST)['previous'], STABLE)
            self.assertEqual(sid, rpc())
            p.stdin.close()
            self.assertEqual(p.wait(12), 0)

    def test_invalid_selector_or_tamper_cannot_publish(self):
        original = self.index.read_bytes()
        self.invoke('use', '../v1.5.0', ok=False)
        self.invoke('deploy', 'relative', ok=False)
        (self.root / 'versions' / STABLE / NAME).write_bytes(b'broken')
        self.invoke('rollback', ok=False)
        self.assertEqual(self.index.read_bytes(), original)
        self.assertEqual(self.invoke('--version'), RUST[1:].encode())

    def test_extra_or_missing_runtime_file(self):
        self.command('use', STABLE)
        original = self.index.read_bytes()
        runtime = self.root / 'versions' / RUST / 'FreehandRuntime'
        plug = runtime / 'unexpected.dll'
        plug.write_bytes(b'unmanaged')
        self.invoke('use', RUST, ok=False)
        plug.unlink()
        (runtime / 'FreehandRuntime.exe').unlink()
        self.invoke('rollback', ok=False)
        self.assertEqual(self.index.read_bytes(), original)
        self.assertEqual(self.invoke('--version'), b'1.5.0')

    def test_new_slot_fails_smoke_without_publication(self):
        original = self.index.read_bytes()
        release = self.base / 'broken'
        shutil.copytree(self.root / 'versions' / STABLE, release)
        manifest = release / 'release.json'
        meta = json.loads(manifest.read_bytes())
        meta['version'] = '1.5.1'
        manifest.write_text(json.dumps(meta))
        self.assertIn(b'version mismatch', self.invoke('deploy', release, ok=False))
        self.assertFalse((self.root / 'versions/v1.5.1').exists())
        self.assertEqual(self.index.read_bytes(), original)

    def test_missing_registration_and_orphan_slot(self):
        self.index.unlink()
        self.invoke('--version', ok=False)
        self.assertIsNone(self.command('install', package / 'versions' / STABLE)['active'])
        self.assertEqual(self.command('use', STABLE)['active'], STABLE)
        self.assertEqual(self.command('deploy', package / 'versions' / RUST)['previous'], STABLE)
        self.assertTrue(self.command('verify')['ok'])

    def test_session_paths_do_not_expose_text(self):
        journal = self.home / 'orca-bridge/sessions'
        journal.mkdir(parents=True)
        sid = '20261229-101010-abcdef'
        native = self.home / 'sessions' / sid / 'transcript.json'
        native.parent.mkdir(parents=True)
        native.write_text('PRIVATE')
        row = dict(type='custom', customType='freehand.orca.v1', data=dict(id=sid))
        (journal / 'a.jsonl').write_text('{"role":"user","text":"PRIVATE"}\n' + json.dumps(row) + '\n{')
        data = self.command('session-paths')
        self.assertNotIn('PRIVATE', str(data))
        self.assertEqual(Path(data['sessions'][0]['transcript']), native)
        self.assertTrue(data['sessions'][0]['exists'])

    def test_concurrent_writer_blocked(self):
        import msvcrt

        original = self.index.read_bytes()
        with (self.root / 'deploy.lock').open('r+b') as f:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            self.assertIn(b'Another deployment', self.invoke('rollback', ok=False))
        self.assertEqual(self.index.read_bytes(), original)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('package', type=Path)
    package = parser.parse_args().package.resolve()
    unittest.main(argv=['manager_windows'], verbosity=2)
