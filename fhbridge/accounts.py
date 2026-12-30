"""Account administration. Only Freehand performs browser login and maintains credentials."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import uuid

from . import compat, native

DESKTOP = 'desktop'


def reject(code):
    raise compat.Incompatible(code, 'Account selection failed. No fallback.')


def read(root):
    path = root / 'orca-bridge/accounts.json'
    if not path.exists():
        return {'version': 1, 'default': DESKTOP, 'profiles': []}
    if not compat.local_file(path):
        reject('BAD_ACCOUNT_REGISTRY')
    data = compat.read_json(path)
    if data['version'] != 1 or not isinstance(data['profiles'], list):
        reject('BAD_ACCOUNT_REGISTRY')
    return data


def folder(root, profile):
    key = profile['key']
    if not re.fullmatch('[a-f0-9]{32}', key):
        reject('BAD_PROFILE_KEY')
    path = root / 'orca-bridge/accounts' / key
    if path.resolve() != path or not path.is_dir():
        reject('ACCOUNT_DIRECTORY_MISSING')
    return path


def identity(root, home):
    # Use the native login-status API, not credential files. Record only an identity comparison tag.
    native.runtime(root)
    from freehand.runtime.auth import Store

    store = Store(home)
    if not store.has_login():
        return None
    subject = (store.active() or {}).get('subject')
    if not isinstance(subject, str) or not subject:
        return None
    return hashlib.sha256(('FreehandOrca profile identity\0' + subject).encode()).hexdigest()


def named(root, home, key, model):
    p = next((p for p in read(root)['profiles'] if p['key'] == key and p['enabled']), None)
    if not p or folder(root, p) != home or p['model'] != model:
        reject('ACCOUNT_DISABLED')
    owner = identity(root, home)
    if not owner:
        reject('ACCOUNT_LOGIN_REQUIRED')
    if owner != p['owner']:
        reject('ACCOUNT_CHANGED')
    return owner


def require_official(cfg):
    from freehand.runtime import providers

    url = providers.get(providers.RESPONSES).api_base
    if (
        cfg.get('provider') != providers.RESPONSES
        or cfg.get('auth') != 'chatgpt'
        or (cfg.get('api_base') or url).rstrip('/') != url.rstrip('/')
        or cfg.get('gateway')
    ):
        reject('ACCOUNT_PROVIDER_CHANGED')


def check_turn(root, home, meta):
    if not meta.get('account'):
        return None
    owner = named(root, home, meta['account'], meta['model'])
    require_official(compat.read_json(home / 'config.json'))
    if meta['sid']:
        require_official(compat.read_json(home / 'sessions' / meta['sid'] / 'config.json'))
    return owner


def login(base, home, first):
    exe = compat.cli_file(compat.selected(base))
    args = [exe, 'login'] + (['--new-account'] if first else [])
    env = compat.child_env(home)
    # Freehand handles its own browser callback. No login data is captured in the bridge.
    try:
        result = subprocess.run(args, env=env, cwd=home, stdout=sys.stderr, stderr=sys.stderr, timeout=630)
    except subprocess.TimeoutExpired:
        reject('LOGIN_TIMEOUT')
    if result.returncode:
        reject('LOGIN_FAILED')
    owner = identity(base, home)
    if not owner:
        reject('ACCOUNT_LOGIN_REQUIRED')
    return owner


@contextlib.contextmanager
def writer(root):
    import msvcrt

    base = root / 'orca-bridge'
    base.mkdir(exist_ok=True)
    path = base / 'accounts.lock'
    if base.resolve() != base or path.resolve() != path:
        reject('BAD_ACCOUNT_REGISTRY')
    with path.open('a+b') as f:
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            reject('ACCOUNT_MANAGER_BUSY')
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def create(root, data, name):
    if (
        not re.fullmatch(r'[\w-]{1,32}', name)
        or name.startswith('-')
        or name.casefold() == DESKTOP
        or any(p['name'].casefold() == name.casefold() for p in data['profiles'])
    ):
        reject('INVALID_OR_EXISTING_NAME')
    if len(data['profiles']) >= 64:
        reject('ACCOUNT_LIMIT')
    config = compat.read_json(root / 'config.json')
    model = config['model']
    if not re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}', model):
        reject('SELECT_CHATGPT_MODEL_FIRST')
    parent = root / 'orca-bridge/accounts'
    parent.mkdir(exist_ok=True)
    if parent.resolve() != parent:
        reject('BAD_ACCOUNT_DIRECTORY')
    key = uuid.uuid4().hex
    slug = name.lower() if name.isascii() else key[:12]
    if any(
        p['slug'] == slug or f'acct-{p["slug"]}-{p["model"]}' == f'acct-{slug}-{model}' for p in data['profiles']
    ):
        reject('INVALID_OR_EXISTING_NAME')
    # A failed/cancelled or duplicate sign-in must not leave a forgotten account directory.
    with tempfile.TemporaryDirectory(dir=parent, prefix='.pending-') as stage:
        home = Path(stage).resolve()
        # Only non-secret inference settings are initialized. No API keys, gateways or project grants.
        compat.save_json(
            home / 'config.json',
            dict(
                provider='openai-responses',
                auth='chatgpt',
                model=model,
                reasoning_effort=config.get('reasoning_effort') or 'medium',
            ),
        )
        if compat.selected(root) != compat.DEFAULT:
            compat.configure(home, compat.selected(root))
        owner = login(root, home, True)
        if any(p['owner'] == owner for p in data['profiles']):
            reject('ACCOUNT_ALREADY_REGISTERED')
        home.rename(parent / key)
    p = dict(name=name, key=key, slug=slug, model=model, owner=owner, enabled=True)
    data['profiles'].append(p)
    return p


def edit(root, action, name):
    with writer(root):
        data = read(root)
        p = next((p for p in data['profiles'] if p['name'] == name), None)
        if action == 'add':
            p = create(root, data, name)
        elif action == 'use' and name == DESKTOP:
            data['default'] = DESKTOP
        elif not p:
            reject('UNKNOWN_ACCOUNT')
        elif action == 'use':
            named(root, folder(root, p), p['key'], p['model'])
            data['default'] = p['key']
        elif action == 'login':
            if login(root, folder(root, p), False) != p['owner']:
                reject('ACCOUNT_CHANGED')
            p['enabled'] = True
        elif action == 'remove':
            if data['default'] == p['key']:
                reject('SELECT_ANOTHER_DEFAULT_FIRST')
            p['enabled'] = False
        elif action == 'enable':
            if identity(root, folder(root, p)) != p['owner']:
                reject('ACCOUNT_LOGIN_REQUIRED')
            p['enabled'] = True
        else:
            reject('UNKNOWN_ACTION')
        compat.save_json(root / 'orca-bridge/accounts.json', data)
    return data


def describe(root, data, status=False):
    rows = [
        dict(
            name=DESKTOP,
            modelId='freehand/' + compat.read_json(root / 'config.json')['model'],
            default=data['default'] == DESKTOP,
            enabled=True,
            source='desktop',
        )
    ]
    if status:
        rows[0]['signedIn'] = bool(identity(root, root))
    for p in data['profiles']:
        row = dict(
            name=p['name'],
            modelId=f'freehand/acct-{p["slug"]}-{p["model"]}',
            default=data['default'] == p['key'],
            enabled=p['enabled'],
            source='isolated',
        )
        if status:
            try:
                row['signedIn'] = identity(root, folder(root, p)) == p['owner']
            except (ValueError, OSError):
                row['signedIn'] = False
        rows.append(row)
    return {'ok': True, 'accounts': rows}


def manage(root, argv):
    parser = argparse.ArgumentParser(prog='FreehandOrca account', allow_abbrev=False)
    parser.add_argument(
        'action', choices=('list', 'status', 'add', 'login', 'remove', 'use', 'enable', 'sessions')
    )
    parser.add_argument('name', nargs='?')
    parser.add_argument('--json', action='store_true')
    try:
        a = parser.parse_args(argv)
    except SystemExit:
        reject('USAGE: account --help')
    if a.action in ('list', 'status'):
        if a.name:
            reject('UNEXPECTED_ACCOUNT_NAME')
        return describe(root, read(root), a.action == 'status')
    if not a.name:
        reject('ACCOUNT_NAME_REQUIRED')
    if a.action == 'sessions':
        if a.name == DESKTOP:
            home = root
        else:
            p = next((p for p in read(root)['profiles'] if p['name'] == a.name), None)
            if p is None:
                reject('UNKNOWN_ACCOUNT')
            home = folder(root, p)
        return dict(
            ok=True, name=a.name, journals=str(home / 'orca-bridge/sessions'), native=str(home / 'sessions')
        )
    return describe(root, edit(root, a.action, a.name))


def validate_runtime(root, home, req, cfg):
    require_official(cfg)
    if named(root, home, req['account'], req['model']) != req['owner']:
        reject('ACCOUNT_CHANGED')
