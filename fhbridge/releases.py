"""Offline, opt-in upgrades at a stable executable path. Never edit Orca's own files."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from . import VERSION
from .compat import Incompatible, child_env, doctor, local_file, read_json, save_json

EXE = 'FreehandOrca.exe'
LEGACY = 'freehand_pi.py'
# The verified release and the original local build made from v1.0.4. Do not adopt unknown launchers.
LEGACY_BUILD = {
    '6892c7b0f8228d8df8345af880f12fcbed0cf71f50cc1a4845c51d47bf7b7db7',
    'a14cafe2748e0b52ca387d0c608828a59e698f3c1c9dd01e2b965ac8e3434951',
}
LEGACY_SCRIPT = '7f858829b7602a2b758eab029e60710bd3acb17d8096aad7a1b354d74d9bc3cc'


def require(condition, code):
    if not condition:
        raise Incompatible(code, 'Refusing to change the installation.')


def digest(path):
    require(local_file(path), 'NOT_LOCAL_FILE')
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def manifest(src):
    data = read_json(src.with_name('release.json'))
    require(
        isinstance(data, dict)
        and data.get('name') == 'FreehandOrca'
        and data.get('file') == EXE
        and data.get('platform') == 'win-x64'
        and data.get('version') == VERSION,
        'INVALID_RELEASE',
    )
    require(src.name == EXE and data.get('sha256') == digest(src), 'RELEASE_MISMATCH')
    return dict(version=VERSION, sha256=data['sha256'])


def smoke(exe, version):
    """Contact the candidate, not the actual provider. No user workspace or login required."""
    with tempfile.TemporaryDirectory(prefix='fh-probe-') as tmp:
        (Path(tmp) / 'config.json').write_text('{"model":"offline-probe"}', encoding='utf-8')
        opts = dict(
            cwd=tmp,
            capture_output=True,
            env=child_env(Path(tmp)),
            timeout=25,
            check=True,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
        )
        try:
            result = subprocess.run([exe, '--version'], **opts)
            require(result.stdout.strip() == version.encode(), 'VERSION_MISMATCH')
            result = subprocess.run(
                [exe, '--mode', 'rpc', '--no-tools', '--no-mcp', '--no-session'],
                input=b'{"id":"probe","type":"get_available_models"}\n',
                **opts,
            )
            reply = json.loads(result.stdout)
            model = reply['data']['models'][0]
            require(
                reply['id'] == 'probe'
                and reply['success'] is True
                and model['provider'] == 'freehand'
                and model['id'] == 'offline-probe',
                'RPC_SMOKE_FAILED',
            )
        except (OSError, subprocess.SubprocessError, KeyError, IndexError, TypeError, json.JSONDecodeError) as e:
            raise Incompatible('RPC_SMOKE_FAILED', 'Candidate did not pass the offline RPC check.') from e


@contextmanager
def locked(root):
    root.mkdir(parents=True, exist_ok=True)
    require(root.resolve() == root, 'INVALID_TARGET')
    lock = root / 'deploy.lock'
    require(not lock.is_symlink(), 'INVALID_TARGET')
    with lock.open('a+b') as f:
        f.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt

                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            raise Incompatible('UPDATE_BUSY', 'Another installer is running.') from e
        yield


class Installation:
    def __init__(self, target):
        require(
            target.is_absolute()
            and not str(target).startswith(('\\\\', '//'))
            and target != target.parent
            and target.resolve() == target,
            'INVALID_TARGET',
        )
        self.exe = target / EXE
        self.root = target / '.fh-versions'
        self.state = self.root / 'installed.json'
        self.pending = self.root / 'pending.json'
        require(self.root.resolve() == self.root and not self.exe.is_symlink(), 'INVALID_TARGET')

    def verify(self, item, path):
        if item is None:
            require(not path.exists(), 'UNMANAGED_INSTALL')
            return
        require(
            isinstance(item, dict)
            and isinstance(item.get('version'), str)
            and re.fullmatch(r'\d+\.\d+\.\d+', item['version'])
            and digest(path) == item.get('sha256'),
            'INSTALL_MISMATCH',
        )
        if item['version'] == '1.0.4':
            require(
                item['sha256'] in LEGACY_BUILD and digest(self.exe.with_name(LEGACY)) == LEGACY_SCRIPT,
                'LEGACY_MISMATCH',
            )

    def current(self):
        if self.state.is_file():
            data = read_json(self.state)
            require(isinstance(data, dict) and 'active' in data and 'previous' in data, 'INVALID_STATE')
        else:
            active = None
            if self.exe.exists():
                require(digest(self.exe) in LEGACY_BUILD, 'UNMANAGED_INSTALL')
                active = {'version': '1.0.4', 'sha256': digest(self.exe)}
            data = dict(active=active, previous=None)
        self.verify(data['active'], self.exe)
        return data

    def backup(self, item):
        key = item['sha256']
        require(isinstance(key, str) and re.fullmatch(r'[a-f0-9]{64}', key), 'INVALID_STATE')
        return self.root / (key + '.bin')

    def place(self, item, dst, source=None):
        if item is None:
            dst.unlink(missing_ok=True)
            return
        src = source or self.backup(item)
        self.verify(item, src)
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            staged = Path(tmp) / EXE
            shutil.copy2(src, staged)
            self.verify(item, staged)
            os.replace(staged, dst)

    def recover(self):
        # A crash after replacement but before commit must not bless an unverified executable.
        intent = read_json(self.pending)
        before, next_item = intent['before'], intent['next']
        if self.exe.exists() and digest(self.exe) == next_item.get('sha256'):
            self.place(before['active'], self.exe)
        self.verify(before['active'], self.exe)
        save_json(self.state, before)
        self.pending.unlink()
        return {'ok': True, 'action': 'recovered', **before}

    def change(self, source=None):
        with locked(self.root):
            if self.pending.exists():
                return self.recover()
            before = self.current()
            old = before['active']
            if source:
                new = manifest(source)
                if new == old:
                    return {'ok': True, 'action': 'unchanged', **before}
            else:
                new = before['previous']
                require(new is not None, 'NO_PREVIOUS_VERSION')
                self.verify(new, self.backup(new))
            if old:
                self.place(old, self.backup(old), self.exe)
            after = dict(active=new, previous=old)
            save_json(self.pending, {'before': before, 'next': new})
            try:
                self.place(new, self.exe, source)
                smoke(self.exe, new['version'])
                save_json(self.state, after)
                self.pending.unlink()
            except Exception as exc:
                # A locked Windows exe may reject the replace. Never kill an active chat to force it.
                try:
                    self.recover()
                except Exception as recovery:
                    raise Incompatible(
                        'RECOVERY_PENDING', 'Close active chats, then run recovery.'
                    ) from recovery
                raise Incompatible('UPDATE_REVERTED', 'Could not activate; previous state restored.') from exc
            return {'ok': True, 'action': 'deployed' if source else 'rolled-back', **after}


def manage(args, home):
    deploy = args.deploy_to
    target = deploy or args.rollback_at or args.status_at
    inst = Installation(target)
    if args.status_at:
        if inst.pending.exists():
            return {'ok': False, 'errors': ['RECOVERY_PENDING']}
        return {'ok': True, **inst.current()}
    source = Path(sys.executable).resolve()
    require(source.parent != target, 'RUN_FROM_RELEASE_DIRECTORY')
    if deploy:
        require(getattr(sys, 'frozen', False), 'RUN_FROM_RELEASE_DIRECTORY')
        manifest(source)
        report = doctor(home)
        if not report['ok']:
            return report
    return inst.change(source if deploy else None)
