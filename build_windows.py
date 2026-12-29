"""Build a self-contained Windows x64 binary with the pinned build environment."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile

BASE = Path(__file__).resolve().parent
NAME = 'FreehandOrca'


def smoke(exe: Path, version: str) -> None:
    # Simulate the end user's machine: no Python on PATH, no model, no existing sessions.
    with tempfile.TemporaryDirectory(prefix='fh-构建 ') as tmp:
        system = os.environ['SystemRoot']
        env = dict(
            os.environ,
            PATH=os.pathsep.join([system, str(Path(system) / 'System32')]),
            FREEHAND_HOME=tmp,
            PYTHONHOME='missing',
            PYTHONPATH='missing',
        )
        (Path(tmp) / 'config.json').write_text('{"model":"fixture"}', encoding='utf-8')
        opts = dict(cwd=tmp, capture_output=True, env=env, timeout=30, check=True)
        if subprocess.run([exe, '--version'], **opts).stdout.strip().decode() != version:
            raise RuntimeError('Launcher version mismatch')
        probe = subprocess.run(
            [exe, '--mode', 'rpc', '--no-session', '--no-tools', '--no-mcp'],
            input=b'{"id":"probe","type":"get_available_models"}\n',
            **opts,
        )
        model = json.loads(probe.stdout)['data']['models'][0]
        if (model['provider'], model['id']) != ('freehand', 'fixture') or (Path(tmp) / 'sessions').exists():
            raise RuntimeError('Unexpected RPC response')


def freeze(tmp: Path, release: Path, name: str, entry: Path, *, single: bool) -> None:
    subprocess.run(
        [
            sys.executable,
            '-I',
            '-m',
            'PyInstaller',
            '--onefile' if single else '--onedir',
            '--console',
            '--noupx',
            '--clean',
            '--paths',
            str(BASE),
            '--add-data',
            str(BASE / 'fhbridge/extensions.mjs') + ':fhbridge',
            *[
                f'--hidden-import={m}'
                for m in [
                    'http.server',
                    'http.client',
                    'urllib.request',
                    'ssl',
                    'webbrowser',
                    'getpass',
                    'shlex',
                    'email.utils',
                    'secrets',
                    'platform',
                    'ctypes',
                    'ctypes.wintypes',
                    'uuid',
                    'urllib.robotparser',
                    'asyncio',
                    'http.cookies',
                    'importlib.util',
                    'concurrent.futures',
                    'queue',
                    'signal',
                ]
            ],
            '--log-level',
            'WARN',
            '--name',
            name,
            '--distpath',
            release,
            '--workpath',
            tmp / 'build',
            '--specpath',
            tmp,
            entry,
        ],
        check=True,
        cwd=BASE,
        env=dict(os.environ, PYINSTALLER_CONFIG_DIR=str(tmp / 'cache')),
    )


def build(out: Path) -> None:
    if os.name != 'nt' or platform.machine().lower() not in ('amd64', 'x86_64') or sys.maxsize <= 2**32:
        sys.exit('Build on 64-bit Windows with 64-bit Python.')
    if out.exists():
        sys.exit(f'Refusing to overwrite {out}. Choose a fresh release directory.')
    version = subprocess.check_output(
        [sys.executable, '-I', '-B', BASE / 'freehand_pi.py', '--version'], text=True
    ).strip()
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='fh-build-', dir=out.parent) as tmp:
        tmp = Path(tmp)
        release = tmp / 'release'
        freeze(tmp, release, NAME, BASE / 'freehand_pi.py', single=True)
        exe = release / (NAME + '.exe')
        smoke(exe, version)
        manifest = {
            'name': NAME,
            'version': version,
            'platform': 'win-x64',
            'file': exe.name,
            'sha256': hashlib.sha256(exe.read_bytes()).hexdigest(),
        }
        (release / 'release.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
        release.rename(out)
    print(f'{out / exe.name} ({version}): version and offline RPC smoke tests passed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dir', type=Path, help='Fresh directory, e.g. dist/v1.1.0')
    build(parser.parse_args().dir.resolve())
