"""Read-only profile policy and live grant regression tests; never open a personal Orca database."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fhbridge import compat, context, orca_trust


def profile(base, rows, enabled=True, active='local-default', kind='local'):
    db = base / 'profiles' / active / 'profile-state.db'
    db.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute('CREATE TABLE IF NOT EXISTS profile_state_documents(domain TEXT PRIMARY KEY,payload TEXT)')
        conn.executemany(
            'INSERT OR REPLACE INTO profile_state_documents VALUES (?,?)',
            [('settings', json.dumps({'agentWorkspaceTrustEnabled': enabled})), ('repos', json.dumps(rows))],
        )
    compat.save_json(
        base / 'orca-profile-index.json',
        dict(schemaVersion=1, activeProfileId=active, profiles=[dict(id=active, kind=kind)]),
    )
    return db


class TrustSync(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = tmp / 'freehand'
        self.base = tmp / 'profile'
        self.folder = tmp / 'project 项目'
        self.folder.mkdir()
        self.other = tmp / 'other'
        self.other.mkdir()
        self.enterContext(patch.dict(os.environ, ORCA_USER_DATA_PATH=str(self.base)))
        self.row = dict(path=self.folder.as_posix(), kind='folder')
        compat.save_json(self.home / 'config.json', dict(projects={str(self.other): 'trusted'}))

    def test_add_remove_with_no_persistent_grant(self):
        config = self.home / 'config.json'
        before = config.read_bytes()
        self.assertFalse(context.report(self.home, self.folder)['projectInstructions'])
        db = profile(self.base, [self.row])
        original = db.read_bytes()
        self.assertEqual(context.report(self.home, self.folder)['decision'], 'orca-project')
        self.assertEqual(context.orca_report(self.home)['automatic'], 1)
        self.assertEqual(original, db.read_bytes())
        profile(self.base, [])
        self.assertFalse(context.report(self.home, self.folder)['projectInstructions'])
        self.assertEqual(context.report(self.home, self.other)['decision'], 'trusted')
        self.assertEqual(config.read_bytes(), before)
        self.assertEqual(list(self.home.iterdir()), [config])

    def test_policy_is_live_and_explicit_denial_wins(self):
        for flag in [False, None, 1, 'true']:
            profile(self.base, [self.row], enabled=flag)
            self.assertFalse(context.trust(self.folder, {}))
        profile(self.base, [dict(self.row, agentWorkspaceTrust='pre-trust')])
        self.assertTrue(context.trust(self.folder, {}))
        self.assertFalse(context.trust(self.folder, {str(self.folder): 'untrusted'}))
        for extra in [
            dict(agentWorkspaceTrust='agent-asks'),
            dict(agentWorkspaceTrust='unknown'),
            dict(hiddenAt=1),
            dict(hidden=True),
            dict(connectionId='remote'),
            dict(repoHostId='wsl-1'),
            dict(kind='unknown'),
            dict(kind='git'),
        ]:
            profile(self.base, [{**self.row, **extra}])
            self.assertFalse(context.trust(self.folder, {}), extra)
        profile(self.base, [self.row, self.row])
        self.assertFalse(context.trust(self.folder, {}))

    def test_only_exact_local_folder_never_ancestor_or_nested_repository(self):
        child = self.folder / 'child'
        child.mkdir()
        profile(self.base, [self.row])
        self.assertFalse(context.trust(child, {}))
        self.assertFalse(context.trust(self.folder.parent, {}))
        self.assertFalse(context.trust(self.other, {}))
        subprocess.run(['git', '-C', str(child), 'init', '-q'], check=True)
        self.assertFalse(context.trust(child, {}))
        for path in (
            '.',
            '..',
            str(self.folder.anchor),
            str(Path.home()),
            '//host/share/project',
            str(self.folder / '..' / 'other'),
        ):
            self.assertIsNone(orca_trust.project_path(path))

    def test_unknown_or_switched_profile_drops_grants(self):
        profile(self.base, [self.row])
        self.assertTrue(context.trust(self.folder, {}))
        db = profile(self.base, [], active='second')
        self.assertFalse(context.trust(self.folder, {}))
        profile(self.base, [self.row], kind='remote')
        self.assertFalse(context.trust(self.folder, {}))
        profile(self.base, [self.row], active='second')
        db.write_bytes(b'invalid SQLite')
        self.assertFalse(context.trust(self.folder, {}))
        (self.base / 'orca-profile-index.json').write_text('not JSON')
        self.assertFalse(context.trust(self.folder, {}))
        self.assertTrue(context.trust(self.other, {str(self.other): 'trusted'}))

    def test_git_child_inherits_only_valid_origin(self):
        def git(*args):
            subprocess.run(['git', '-C', str(self.folder), *args], capture_output=True, check=True)

        git('init', '-q')
        git(
            '-c',
            'user.name=test',
            '-c',
            'user.email=t@example.invalid',
            'commit',
            '-qm',
            'base',
            '--allow-empty',
        )
        child = self.folder.parent / 'linked'
        git('worktree', 'add', '--detach', str(child))
        row = dict(self.row, kind='git')
        profile(self.base, [row])
        self.assertEqual(context.decision(child, {})['decision'], 'orca-worktree')
        self.assertFalse(context.trust(child, {str(child): 'untrusted'}))
        self.assertFalse(context.trust(child, {str(self.folder): 'untrusted'}))
        profile(self.base, [row, dict(path=str(child), kind='git', agentWorkspaceTrust='agent-asks')])
        self.assertFalse(context.trust(child, {}))
        profile(self.base, [])
        self.assertFalse(context.trust(child, {}))
        self.assertTrue(context.trust(child, {str(self.folder): 'trusted'}))
        profile(self.base, [row])
        git('worktree', 'remove', '--force', str(child))
        child.mkdir()
        self.assertFalse(context.trust(child, {}))
