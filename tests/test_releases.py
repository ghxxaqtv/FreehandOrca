"""Transaction tests use only temporary files, no administrator rights or installed programs."""

import hashlib
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fhbridge import VERSION, diagnostics, releases as r


class Deployment(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.inst = r.Installation(self.root / 'install')
        self.source = self.root / r.EXE
        self.probe = self.enterContext(patch.object(r, 'smoke'))
        self.bundle(b'candidate')

    def bundle(self, data):
        self.source.write_bytes(data)
        r.save_json(
            self.root / 'release.json',
            dict(
                version=VERSION,
                platform='win-x64',
                name='FreehandOrca',
                file=r.EXE,
                sha256=hashlib.sha256(data).hexdigest(),
            ),
        )

    def test_activate_noop_and_swap(self):
        self.assertEqual(self.inst.change(self.source)['action'], 'deployed')
        self.assertEqual(self.inst.change(self.source)['action'], 'unchanged')
        self.bundle(b'new build')
        self.inst.change(self.source)
        self.assertEqual(self.inst.exe.read_bytes(), b'new build')
        self.assertEqual(self.inst.change()['action'], 'rolled-back')
        self.assertEqual(self.inst.exe.read_bytes(), b'candidate')
        self.inst.change()
        self.assertEqual(self.inst.exe.read_bytes(), b'new build')

    def test_unknown_target_not_overwritten(self):
        self.inst.exe.parent.mkdir()
        self.inst.exe.write_bytes(b'unrelated')
        with self.assertRaisesRegex(ValueError, 'UNMANAGED_INSTALL'):
            self.inst.change(self.source)
        self.assertEqual(self.inst.exe.read_bytes(), b'unrelated')
        self.probe.assert_not_called()

    def test_tamper_and_bad_backup(self):
        self.source.write_bytes(b'damaged')
        with self.assertRaisesRegex(ValueError, 'RELEASE_MISMATCH'):
            self.inst.change(self.source)
        self.assertFalse(self.inst.exe.exists())
        self.bundle(b'A')
        self.inst.change(self.source)
        self.bundle(b'B')
        result = self.inst.change(self.source)
        self.inst.backup(result['previous']).write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'INSTALL_MISMATCH'):
            self.inst.change()
        self.assertEqual(self.inst.exe.read_bytes(), b'B')

    def test_failed_activation_restores_previous_or_empty(self):
        for old in [None, b'working']:
            if old:
                self.bundle(old)
                self.inst.change(self.source)
            self.probe.side_effect = RuntimeError('RPC check failed')
            self.bundle(b'failure')
            with self.assertRaisesRegex(ValueError, 'UPDATE_REVERTED'):
                self.inst.change(self.source)
            self.assertFalse(self.inst.pending.exists())
            self.assertEqual(self.inst.exe.read_bytes() if self.inst.exe.exists() else None, old)
            self.probe.side_effect = None

    def test_interrupted_activation_recovers_without_chaining_another_upgrade(self):
        self.inst.change(self.source)
        self.bundle(b'new')
        self.probe.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.inst.change(self.source)
        self.assertTrue(self.inst.pending.exists())
        self.assertEqual(self.inst.change()['action'], 'recovered')
        self.assertEqual(self.inst.exe.read_bytes(), b'candidate')
        self.assertFalse(self.inst.pending.exists())

    def test_external_changes_to_active_are_preserved(self):
        self.inst.change(self.source)
        self.inst.exe.write_bytes(b'manual edit')
        with self.assertRaisesRegex(ValueError, 'INSTALL_MISMATCH'):
            self.inst.change(self.source)
        self.assertEqual(self.inst.exe.read_bytes(), b'manual edit')

    def test_log_limit_and_secret_exclusion(self):
        for code in ['key=do-not-store', 'Freehand RESPONSE', 'a' * 200]:
            diagnostics.log(self.root, code)
        for _ in range(56):
            diagnostics.log(self.root, 'TURN_FAILED')
        rows = diagnostics.recent(self.root)['events']
        self.assertEqual(len(rows), 50)
        self.assertTrue(all(set(row) == {'time', 'event', 'version'} for row in rows))
        self.assertTrue(all(row['event'] == 'TURN_FAILED' for row in rows))
        path = next(self.root.rglob('*.log'))
        with patch.object(diagnostics, 'LIMIT', path.stat().st_size):
            diagnostics.log(self.root, 'NO_MORE')
        self.assertNotIn(b'NO_MORE', path.read_bytes())
