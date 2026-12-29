"""Read the local Orca profile's current policy. Never cache grants or edit either application."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import sqlite3

from .compat import local_file, read_json


@dataclass(frozen=True)
class Project:
    kind: str
    blocked: str | None = None


@dataclass
class Catalog:
    state: str
    entries: dict[Path, Project] = field(default_factory=dict)
    skipped: int = 0


def profile_db():
    # The CLI lists projects but not the global workspace trust switch. Read both settings
    # and projects from the same active local profile / SQLite snapshot, never a remote host.
    custom = os.environ.get('ORCA_USER_DATA_PATH')
    base = Path(custom) if custom else Path(os.environ.get('APPDATA', Path.home() / 'AppData/Roaming')) / 'Orca'
    if not base.is_absolute() or str(base).startswith(('\\\\', '//')) or base.resolve() != base:
        raise ValueError('Invalid Orca profile root')
    index_file = base / 'orca-profile-index.json'
    if not local_file(index_file):
        raise ValueError('No active profile')
    index = read_json(index_file)
    active = index['activeProfileId']
    if (
        index.get('schemaVersion') != 1
        or not isinstance(active, str)
        or not re.fullmatch(r'[\w-]{1,96}', active)
        or not any(p['id'] == active and p['kind'] == 'local' for p in index['profiles'])
    ):
        raise ValueError('Unknown Orca profile')
    db = base / 'profiles' / active / 'profile-state.db'
    if not local_file(db):
        raise ValueError('Missing local profile')
    return db


def project_path(value):
    if not isinstance(value, str) or not value.strip() or value.startswith(('\\\\', '//')) or '\0' in value:
        return None
    path = Path(value)
    # Do not expand relative paths, env vars, local device aliases, network shares or directory links.
    if not path.is_absolute() or path == path.parent or '..' in path.parts or Path.home().is_relative_to(path):
        return None
    if os.name == 'nt':
        import ctypes

        if not re.fullmatch('[A-Za-z]:', path.drive) or ctypes.windll.kernel32.GetDriveTypeW(path.anchor) != 3:
            return None
    return path


def local(row):
    if any(row.get(k) for k in ('connectionId', 'sshConnectionId', 'remoteHostId', 'wslDistro', 'isRemote')):
        return False
    return all(row.get(k) in (None, 'local') for k in ('repoHostId', 'host', 'hostId'))


def catalog():
    """Errors, profile changes, missing controls and unsupported schemas never grant access."""
    try:
        db = profile_db()
        with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=0.25)) as conn:
            conn.execute('PRAGMA query_only=ON')
            conn.execute('PRAGMA trusted_schema=OFF')
            # JSON type, not truthiness: only an explicit true enables automatic grants.
            rows = dict(
                conn.execute("""SELECT domain, CASE WHEN domain='settings'
                THEN json_type(payload,'$.agentWorkspaceTrustEnabled') ELSE payload END
                FROM profile_state_documents WHERE domain IN ('settings','repos')""")
            )
        if db != profile_db():
            return Catalog('unavailable')
        if rows.get('settings') == 'false':
            return Catalog('disabled')
        if rows.get('settings') != 'true':
            return Catalog('unavailable')
        repos = json.loads(rows['repos'])
        if not isinstance(repos, list):
            return Catalog('unavailable')
        result = Catalog('enabled')
        for row in repos:
            if not isinstance(row, dict) or not local(row):
                result.skipped += 1
                continue
            path = project_path(row.get('path'))
            if not path:
                result.skipped += 1
                continue
            kind = row.get('kind', 'git')
            reason = None
            if path in result.entries:
                reason = 'duplicate'
            elif row.get('hiddenAt') is not None or row.get('hidden') or row.get('deletedAt'):
                reason = 'hidden'
            elif row.get('agentWorkspaceTrust', 'pre-trust') != 'pre-trust':
                reason = 'agent-asks'
            elif kind not in ('git', 'folder'):
                reason = 'unknown-kind'
            result.entries[path] = Project(kind, reason)
        return result
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, sqlite3.Error):
        return Catalog('unavailable')
