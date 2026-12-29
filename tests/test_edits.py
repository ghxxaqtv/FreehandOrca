from pathlib import Path
import sys
import unittest
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fhbridge.edits import Edits


class Ownership(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.work = root / 'work'
        self.work.mkdir()
        self.path = self.work / 'owned.txt'
        self.edits = Edits(self.work, root / 'backups')

    def test_multi_write_original_bytes_and_preexisting_edits(self):
        old = b'\xef\xbb\xbfExisting changes\r\n'
        self.path.write_bytes(old)
        self.edits.write('owned.txt', 'first')
        self.edits.write('owned.txt', 'second')
        self.assertEqual(self.edits.finish(True)['restored'], ['owned.txt'])
        self.assertEqual(self.path.read_bytes(), old)

    def test_untracked_new_file_and_other_changes(self):
        other = self.work / 'other'
        other.write_bytes(b'unrelated')
        self.edits.write('owned.txt', 'created')
        other.write_bytes(b'concurrent')
        self.edits.finish(True)
        self.assertFalse(self.path.exists())
        self.assertEqual(other.read_bytes(), b'concurrent')

    def test_user_edit_survives_second_write_and_rollback(self):
        self.edits.write('owned.txt', 'created')
        self.path.write_bytes(b'human')
        with self.assertRaises(ValueError):
            self.edits.write('owned.txt', 'changed')
        self.assertEqual(self.edits.finish(True)['conflicts'], ['owned.txt'])
        self.assertEqual(self.path.read_bytes(), b'human')

    def test_protected_targets(self):
        for target in ['../other.txt', '.git/config', str(self.path), 'a:stream', '']:
            with self.assertRaises(ValueError):
                self.edits.write(target, 'bad')
        self.assertEqual(list(self.work.iterdir()), [])
