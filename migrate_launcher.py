"""One-time, opt-in Windows migration of an idle, managed v1.5.0 installation.

This program never stops the desktop, RPC sessions or running tasks. It only accepts
locally built packages from trusted sources, like the release installer itself.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

EXE = 'FreehandOrca.exe'
STABLE = 'v1.5.0'


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def sha(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def run(argv):
    result = subprocess.run(argv, capture_output=True, stdin=subprocess.DEVNULL, timeout=80)
    require(result.returncode == 0, f'Command failed: {Path(argv[0]).name} {argv[1]}')
    return json.loads(result.stdout)


def checked(exe, *argv):
    value = run([exe, *argv, '--json'])
    require(value.get('ok'), f'Check failed: {argv[0]}')
    return value


def workers(orca, bridge_only=False):
    # Local CLI only; never read chats or send messages. Do not assume that an inaccessible host is idle.
    catalog = checked(orca, 'agent', 'list', '--environment', 'local')['result']
    require(not catalog['truncated'], 'Incomplete Orca agent list')
    rows = catalog['agents']
    return {
        row['orcaSessionId'] or row.get('paneKey') or 'unknown'
        for row in rows
        if 'working' in (row['state'], row.get('mainAgentState'))
        and (not bridge_only or row['agent'] in ('pi', 'freehand'))
    }


def active_turn():
    # Idle old RPC sessions can remain open indefinitely. Check their *turn* processes instead.
    script = r"""$ErrorActionPreference='Stop'
    $programs=Join-Path $env:LOCALAPPDATA 'Programs\FreehandOrca'
    $turns=@(Get-CimInstance Win32_Process -Filter "Name='FreehandOrca.exe' OR Name='FreehandRuntime.exe'" | Where-Object {
       $_.ExecutablePath -like "$programs\*" -and (!$_.CommandLine -or $_.CommandLine -match '--host-turn|--ipc')
    }); @{turns=$turns.Count} | ConvertTo-Json -Compress"""
    ps = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    return run([ps, '-NoProfile', '-NonInteractive', '-Command', script])['turns'] > 0


def idle(orca, bridge_only=False):
    return not workers(orca, bridge_only) and not active_turn()


def wait_idle(orca, seconds, bridge_only=False):
    start = time.monotonic()
    quiet = None
    previous = None
    while True:
        clear = idle(orca, bridge_only)
        now = time.monotonic()
        if clear:
            if quiet is None:
                quiet = now
            if now - quiet >= 20:
                return
        else:
            quiet = None
        if previous != clear:
            print(
                time.strftime('%H:%M:%S'),
                'Checking for 20s of continuous idle'
                if clear
                else 'Waiting for Orca and Freehand to finish; nothing interrupted.',
                flush=True,
            )
            previous = clear
        require(now - start < seconds, 'Timed out without a quiet window. Original launcher is unchanged.')
        time.sleep(4)


def assert_original(dest, source):
    legacy = dest / '.fh-versions'
    require(not (legacy / 'pending.json').exists(), 'Finish pending v1 recovery first')
    old = json.loads((legacy / 'installed.json').read_bytes())['active']
    require(
        'v' + old['version'] == STABLE
        and sha(dest / EXE) == old['sha256'] == sha(source / 'versions' / STABLE / EXE),
        'Unexpected current or backup version',
    )
    for name in ('active.json', 'versions', 'deploy.lock'):
        require(not (dest / name).exists(), f'Already managed or reserved path exists: {name}')
    return old['sha256']


def preflight(source):
    info = checked(source / EXE, 'versions')
    require(
        info['previous'] == STABLE
        and info['active'].startswith('v2.')
        and sorted(info['versions']) == [STABLE, info['active']],
        'Expected tested Python and Rust release pair',
    )
    for version in info['versions']:
        checked(source / EXE, 'verify', version)
    require(checked(source / EXE, '--doctor').get('transport') == 'rust-rpc', 'Rust runtime check failed')
    return info['active']


def replace_idle(old, staged, saved):
    # A live idle v1 RPC may hold its image open. Keep its image, process and stdin untouched.
    try:
        os.replace(staged, old)
    except PermissionError:
        os.rename(old, saved)
        try:
            os.replace(staged, old)
        except BaseException:
            os.rename(saved, old)
            raise


def migrate(source, dest, orca, seconds, bridge_only=False):
    import msvcrt

    require(source != dest and dest.resolve() == dest and not dest.is_junction(), 'Unexpected install location')
    old = assert_original(dest, source)
    new = preflight(source)
    print('Validated source and old installation:', STABLE, '->', new, flush=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix='fh-migrate-') as scratch:
        work = Path(scratch) / 'staging'
        shutil.copytree(source, work)
        require(sha(source / EXE) == sha(work / EXE) and preflight(work) == new, 'Staging mismatch')
        wait_idle(orca, seconds, bridge_only)
        legacy = dest / '.fh-versions'
        with (legacy / 'deploy.lock').open('r+b') as lock:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            require(assert_original(dest, work) == old, 'Installation changed during wait')
            backup = legacy / (old + '.bin')
            if not backup.exists():
                temp = work / 'legacy.bin'
                shutil.copy2(dest / EXE, temp)
                require(sha(temp) == old, 'Cannot back up stable version')
                os.rename(temp, backup)
            require(sha(backup) == old, 'Unexpected previous backup')
            # Publish dependencies before replacing the only path visible to Orca.
            transferred = []
            switched = False
            try:
                for name in ('versions', 'active.json', 'deploy.lock'):
                    os.rename(work / name, dest / name)
                    transferred.append(name)
                require(idle(orca, bridge_only), 'A task started during migration; version did not change')
                replace_idle(
                    dest / EXE, work / EXE, dest / f'FreehandOrca-1.5.0-running-{uuid.uuid4().hex[:10]}.exe'
                )
                switched = True
                info = checked(dest / EXE, 'versions')
                require(info['active'] == new and info['previous'] == STABLE, 'Unexpected active state')
                require(
                    checked(dest / EXE, '--doctor', '--check-orca')['transport'] == 'rust-rpc',
                    'Rust/Orca validation failed',
                )
            except BaseException:
                if switched:
                    # Never remove a release that a newly opened chat might be using.
                    recovery = checked(dest / EXE, 'use', STABLE)
                    require(recovery['active'] == STABLE, 'Manual recovery required')
                    print('Post-install check failed. New sessions redirected to v1.5.0.', flush=True)
                else:
                    for name in reversed(transferred):
                        os.rename(dest / name, work / name)
                raise
            print(json.dumps(info), flush=True)


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('package', type=Path)
    ap.add_argument('--apply', action='store_true', help='Without this flag, validate and report only.')
    ap.add_argument('--timeout', type=int, default=1800, help='Maximum seconds to wait for a 20s quiet window.')
    ap.add_argument(
        '--bridge-only',
        action='store_true',
        help='Wait for Pi/Freehand only. Still check active bridge worker processes.',
    )
    args = ap.parse_args()
    paths = Path(os.environ['LOCALAPPDATA']) / 'Programs'
    host = paths / 'orca/resources/bin/orca.exe'
    target = paths / 'FreehandOrca'
    src = args.package.resolve()
    try:
        if args.apply:
            migrate(src, target, host, args.timeout, args.bridge_only)
        else:
            assert_original(target, src)
            print(json.dumps(dict(candidate=preflight(src), idle=idle(host, args.bridge_only), changed=False)))
    except (OSError, KeyError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        sys.exit(f'Migration stopped: {exc}')
