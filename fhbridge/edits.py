"""Undo only bridge-owned file writes. Never use Git reset, checkout or clean."""

from __future__ import annotations

import base64
import hashlib
import os
from pathlib import Path
import stat
import tempfile

from .compat import save_json

LIMIT = 4 * 1024 * 1024
TOOL = {
    'name': 'orca_write_file',
    'type': 'function',
    'description': 'Preferred for creating/editing UTF-8 text in this workspace. Use instead of shell writes. '
    'Atomic, with ownership tracking so cancellation can restore unmodified files. Parent must exist.',
    'parameters': {
        'type': 'object',
        'properties': {'path': {'type': 'string'}, 'content': {'type': 'string'}},
        'required': ['path', 'content'],
        'additionalProperties': False,
    },
}


def capture(path):
    if path.is_symlink() or path.resolve() != path:
        raise ValueError('Links and indirect paths cannot be edited.')
    if not path.exists():
        return None, None
    st = path.stat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > LIMIT:
        raise ValueError('Expected a regular text file up to 4 MiB.')
    data = path.read_bytes()
    data.decode('utf-8')
    if b'\0' in data:
        raise ValueError('Binary file.')
    return data, [
        st.st_dev,
        st.st_ino,
        st.st_mtime_ns,
        st.st_ctime_ns,
        st.st_mode,
        hashlib.sha256(data).hexdigest(),
    ]


def replace(path, data, expected, mode=None):
    if data is None:
        if capture(path)[1] != expected:
            raise ValueError('Concurrent edit.')
        path.unlink()
        return None
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None:
            os.chmod(name, stat.S_IMODE(mode))
        stamp = capture(Path(name).resolve())[1]
        if capture(path)[1] != expected:
            raise ValueError('Concurrent edit.')
        if expected is None:
            # link creation is exclusive, unlike os.replace.
            os.link(name, path)
            os.unlink(name)
        else:
            os.replace(name, path)
        actual = capture(path)[1]
        if actual[:3] != stamp[:3] or actual[-1] != stamp[-1]:
            raise ValueError('Concurrent edit after replacement.')
        return actual
    finally:
        Path(name).unlink(missing_ok=True)


class Edits:
    def __init__(self, cwd, folder):
        self.cwd = cwd.resolve()
        self.folder = folder
        self.writes = {}
        self.conflicts = set()

    def file(self, name):
        p = Path(name)
        if (
            not p.parts
            or p.is_absolute()
            or p.anchor
            or ':' in name
            or any(x in ('.', '..') or x.lower().rstrip(' .') == '.git' for x in p.parts)
        ):
            raise ValueError('Use a relative workspace path.')
        dest = self.cwd / p
        if not dest.resolve().is_relative_to(self.cwd) or dest.resolve() != dest or not dest.parent.is_dir():
            raise ValueError('Not an ordinary workspace path.')
        return dest

    def write(self, path, content):
        dest = self.file(path)
        name = str(dest.relative_to(self.cwd))
        if name in self.conflicts:
            raise ValueError('A concurrent edit was already detected.')
        data = content.encode('utf8')
        if len(data) > LIMIT or b'\0' in data:
            raise ValueError('Expected UTF-8 text up to 4 MiB.')
        old, expected = capture(dest)
        previous = self.writes.get(name)
        if previous and previous['after'] != expected:
            self.conflicts.add(name)
            raise ValueError('File changed outside the bridge.')
        if old == data:
            return 'No changes.'
        if previous is None:
            previous = {
                'before': base64.b64encode(old).decode() if old is not None else None,
                'mode': expected[4] if expected else None,
                'after': None,
            }
            self.writes[name] = previous
        save_json(self.folder / 'edits.json', self.writes)
        try:
            previous['after'] = replace(dest, data, expected, previous['mode'])
            save_json(self.folder / 'edits.json', self.writes)
        except (OSError, ValueError):
            self.conflicts.add(name)
            raise
        return 'Saved with cancellation protection.'

    def finish(self, cancelled):
        restored = []
        if cancelled:
            for name, rec in reversed(list(self.writes.items())):
                if name in self.conflicts or rec['after'] is None:
                    continue
                try:
                    dest = self.file(name)
                    data = base64.b64decode(rec['before']) if rec['before'] is not None else None
                    replace(dest, data, rec['after'], rec['mode'])
                    restored.append(name)
                except (OSError, ValueError):
                    self.conflicts.add(name)
        if not self.conflicts:
            (self.folder / 'edits.json').unlink(missing_ok=True)
        return {'restored': restored, 'conflicts': sorted(self.conflicts)}
