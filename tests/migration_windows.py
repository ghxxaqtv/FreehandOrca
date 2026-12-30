"""Exercise migration on temporary installations only. Never query or change live Orca settings."""

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import migrate_launcher as bridge
from test_host import pin_test_cli


class Migrate(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dest = Path(temp.name).resolve() / 'test'
        self.legacy = self.dest / '.fh-versions'
        self.legacy.mkdir(parents=True)
        self.installed = self.dest / bridge.EXE
        shutil.copy2(package / 'versions' / bridge.STABLE / bridge.EXE, self.installed)
        self.sha = bridge.sha(self.installed)
        (self.legacy / 'installed.json').write_text(
            json.dumps({'active': {'version': '1.5.0', 'sha256': self.sha}})
        )
        (self.legacy / 'deploy.lock').touch()

    def test_bridge_only_checks_pi_and_orphaned_turns(self):
        row = dict(agent='antigravity', state='working', orcaSessionId='test')
        catalog = dict(result=dict(agents=[row], truncated=False))
        with (
            patch.object(bridge, 'checked', return_value=catalog),
            patch.object(bridge, 'active_turn', return_value=False) as guard,
        ):
            self.assertFalse(bridge.idle(None))
            self.assertTrue(bridge.idle(None, bridge_only=True))
            row['agent'] = 'pi'
            self.assertFalse(bridge.idle(None, bridge_only=True))
            row['state'] = 'done'
            guard.return_value = True
            self.assertFalse(bridge.idle(None, bridge_only=True))
            guard.return_value = False
            self.assertTrue(bridge.idle(None, bridge_only=True))

    def test_quiet_period_resets(self):
        conditions = [True, True, False, True, True, True, True, True, True]
        with (
            patch.object(bridge, 'idle', side_effect=conditions) as idle,
            patch.object(bridge.time, 'sleep'),
            patch.object(bridge.time, 'monotonic', side_effect=range(0, 40, 4)),
        ):
            bridge.wait_idle(None, 100)
        self.assertEqual(idle.call_count, len(conditions))

    def test_busy_race_does_not_replace(self):
        with (
            patch.object(bridge, 'wait_idle'),
            patch.object(bridge, 'idle', return_value=False),
            patch.object(bridge, 'preflight', return_value='v2.0.0-alpha.5'),
        ):
            with self.assertRaisesRegex(RuntimeError, 'task started'):
                bridge.migrate(package, self.dest, None, 90)
        self.assertEqual(self.sha, bridge.sha(self.installed))
        self.assertFalse((self.dest / 'active.json').exists())
        self.assertFalse((self.dest / 'versions').exists())

    def test_live_idle_rpc_survives_move_and_restore(self):
        home = self.dest / 'test-home'
        home.mkdir()
        (home / 'config.json').write_text('{"model":"offline"}')
        pin_test_cli(home)
        self.enterContext(patch.dict(bridge.os.environ, FREEHAND_HOME=str(home)))
        with subprocess.Popen(
            [self.installed, '--mode', 'rpc', '--no-session'],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            env=dict(bridge.os.environ, FREEHAND_HOME=str(home)),
            cwd=home,
        ) as proc:

            def ask():
                proc.stdin.write(b'{"type":"get_state"}\n')
                proc.stdin.flush()
                return json.loads(proc.stdout.readline())['data']['sessionId']

            sid = ask()
            checked = bridge.checked

            def local(exe, *args):
                # Don't access the real Orca catalog from a test. Check the actual Rust runtime instead.
                if args == ('--doctor', '--check-orca'):
                    args = ('--doctor',)
                return checked(exe, *args)

            with (
                patch.object(bridge, 'wait_idle'),
                patch.object(bridge, 'idle', return_value=True),
                patch.object(bridge, 'checked', local),
            ):
                bridge.migrate(package, self.dest, None, 90)
            self.assertEqual(checked(self.installed, 'versions')['active'], 'v2.0.0-alpha.5')
            self.assertEqual(bridge.sha(self.legacy / (self.sha + '.bin')), self.sha)
            self.assertEqual(checked(self.installed, 'rollback')['active'], bridge.STABLE)
            self.assertEqual(sid, ask())
            proc.stdin.close()
            self.assertEqual(proc.wait(12), 0)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('package', type=Path)
    package = parser.parse_args().package.resolve()
    unittest.main(argv=['migration_windows'], verbosity=2)
