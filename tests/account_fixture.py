"""Separate test-only adapter. No real sign-in or outbound traffic, not imported by the release."""

import os
import sys
from rust import adapter

from fhbridge import accounts, native


def local(event, args):
    if event == 'socket.connect' and args[1][0] != '127.0.0.1':
        raise OSError('Loopback only')


sys.addaudithook(local)


def fake_identity(root, home):
    native.runtime(root)
    marker = home / 'mock-user'
    return marker.read_text() if marker.exists() else None


def fake_login(root, home, first):
    assert root != home
    marker = home / 'mock-user'
    if first:
        marker.write_text(home.name)
        print('TEST_BROWSER_PROMPT', file=sys.stderr, flush=True)
    return fake_identity(root, home)


validate = accounts.validate_runtime


def check(root, home, req, cfg):
    data = cfg.copy()
    endpoint = f'http://127.0.0.1:{int(os.environ["TEST_LOCAL_PORT"])}/{home.name}/v1'
    if data.get('api_base') == endpoint:
        data.pop('api_base')
        data['auth'] = 'chatgpt'
    validate(root, home, req, data)
    cfg.update(auth='none', api_base=endpoint, stream=False)


accounts.identity = fake_identity
accounts.login = fake_login
accounts.validate_runtime = check
adapter.main()
