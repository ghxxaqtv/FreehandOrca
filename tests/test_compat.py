"""No external process, model or user configuration is required."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fhbridge import compat


class Compatibility(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        (self.home / 'config.json').write_text('{"model":"fixture"}')
        self.exe = self.home / 'freehand.exe'
        self.exe.touch()
        self.orca = self.home / 'orca.exe'
        self.orca.touch()
        self.flags = (
            ' -p TASK, --print TASK\n --json --resume ID --model MODEL --effort LEVEL\nUse -p - for stdin.'
        )
        self.catalog = 'freehand/fixture'
        stack.enter_context(patch.object(compat, 'DEFAULT', self.exe))
        stack.enter_context(patch.object(compat, 'orca_file', return_value=self.orca))
        stack.enter_context(patch.object(compat, 'locations', return_value=[self.exe]))
        self.calls = stack.enter_context(patch.object(compat, 'invoke', side_effect=self.invoke))

    def invoke(self, exe, args, *_):
        if exe == self.orca:
            if args == ['--version']:
                return '1.4.324'
            self.assertEqual(args, ['agent', 'models', '--agent', 'pi', '--json'])
            return json.dumps({'result': {'models': [{'id': self.catalog}]}})
        if args == ['--version']:
            return 'freehand 0.2.1'
        self.assertEqual(args, ['--help'])
        return self.flags

    def test_cache_and_invalidation(self):
        self.assertFalse(compat.preflight(self.home)[1]['cached'])
        self.assertTrue(compat.preflight(self.home)[1]['cached'])
        self.assertEqual(self.calls.call_count, 3)
        for path in [self.orca, self.exe]:
            path.write_text('new binary')
            self.assertFalse(compat.preflight(self.home)[1]['cached'])
        (self.home / 'orca-bridge' / 'compatibility.json').write_text('broken')
        self.assertFalse(compat.preflight(self.home)[1]['cached'])

    def test_explicit_pin_only(self):
        new = self.home / 'new' / 'freehand.exe'
        new.parent.mkdir()
        new.touch()
        self.assertIn(str(self.exe), compat.locate(self.home)['candidates'])
        with self.assertRaises(compat.Incompatible):
            compat.configure(self.home, Path('freehand.exe'))
        self.calls.assert_not_called()
        compat.configure(self.home, new)
        self.assertEqual(compat.selected(self.home), new)
        new.unlink()
        with self.assertRaisesRegex(compat.Incompatible, 'CLI_MISSING'):
            compat.preflight(self.home)
        # No automatic fallback to the former executable or to a worktree/PATH lookalike.
        with patch.dict(os.environ, PATH=str(self.home)):
            self.assertEqual(compat.selected(self.home), new)
            self.assertIn(str(self.exe), compat.locate(self.home)['candidates'])
        self.assertEqual(self.calls.call_count, 2)

    def test_native_cli_rejects_wrong_layout_without_changing_pin(self):
        compat.configure(self.home, self.exe)
        other = self.home / 'another' / 'freehand.exe'
        other.parent.mkdir()
        other.touch()
        with self.assertRaisesRegex(compat.Incompatible, 'NATIVE_RUNTIME_UNSUPPORTED'):
            compat.configure(self.home, other, require_native=True)
        self.assertEqual(compat.selected(self.home), self.exe)
        marker = other.parent / '_internal/freehand/runtime/agent.py'
        marker.parent.mkdir(parents=True)
        marker.touch()
        compat.configure(self.home, other, require_native=True)
        self.assertEqual(compat.selected(self.home), other)

    def test_missing_flag_does_not_replace_pin(self):
        self.flags = self.flags.replace('--resume', '--other')
        with self.assertRaisesRegex(compat.Incompatible, 'CLI_FLAGS'):
            compat.configure(self.home, self.exe)
        self.assertFalse((self.home / 'orca-bridge').exists())

    def test_doctor_is_read_only_and_orca_check_explicit(self):
        self.assertTrue(compat.doctor(self.home)['ok'])
        self.assertEqual(self.calls.call_count, 3)
        self.assertTrue(compat.doctor(self.home, check_orca=True)['orcaModelDiscovery'])
        self.catalog = 'pi/original'
        self.assertEqual(compat.doctor(self.home, check_orca=True)['errors'], ['PI_ENTRY_CHANGED'])
        self.assertFalse((self.home / 'orca-bridge').exists())

    def test_schema_gate(self):
        header = {'type': 'session', 'schema': 1, 'resumed': False, 'id': '20261229-000000-abc123'}
        self.assertEqual(compat.validate_event(header, False), 'session')
        for schema in [True, None, 2, '1', []]:
            with self.assertRaisesRegex(compat.Incompatible, 'UNSUPPORTED_SCHEMA'):
                compat.validate_event(dict(header, schema=schema), False)
        for bad in [dict(header, id='..'), dict(header, resumed=None), {}, None, {'type': 'text', 'delta': 'x'}]:
            with self.assertRaises(compat.Incompatible):
                compat.validate_event(bad, False)
        with self.assertRaises(compat.Incompatible):
            compat.validate_event(header, True)
        compat.validate_event({'type': 'result', 'status': 'error', 'summary': 'startup failure'}, False)
