"""Discover trusted tools, perform a no-prompt preflight, validate the JSONL stream."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from . import VERSION

DEFAULT = (
    Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData/Local')
    / 'Programs/Freehand/resources/freehand/freehand.exe'
)
SID = re.compile(r'[0-9]{8}-[0-9]{6}-[0-9a-f]{6}')
SUPPORT = {1: 'jsonl-v1'}
REQUIRED = ('--print', '--json', '--resume', '--model', '--effort')


class Incompatible(ValueError):
    def __init__(self, code, detail):
        self.code = code
        super().__init__(f'{code}: {detail}')


def read_json(path):
    with path.open('r', encoding='utf-8-sig') as src:
        return json.load(src)


def save_json(path, obj):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(obj, f, ensure_ascii=False, allow_nan=False, indent=2)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def child_env(home):
    # Keep Pi's state and the bundler's Python runtime out of the external CLI.
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(('PI_', 'ORCA_PI_', 'FREEHAND_SESSION', '_PYI_'))
    }
    if getattr(sys, 'frozen', False):
        env['PYINSTALLER_RESET_ENVIRONMENT'] = '1'
    env.update(FREEHAND_HOME=str(home), PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
    return env


def prepare_process():
    if os.name == 'nt' and getattr(sys, 'frozen', False):
        # Do not let child processes load our bundled DLLs instead of their own.
        import ctypes

        if not ctypes.windll.kernel32.SetDllDirectoryW(None):
            raise ctypes.WinError()


def local_file(path):
    return (
        path.is_absolute()
        and not str(path).startswith(('\\\\', '//'))
        and path.is_file()
        and not path.is_symlink()
        and path.resolve() == path
    )


def cli_file(path):
    if not isinstance(path, Path) or path.name.lower() != 'freehand.exe' or not local_file(path):
        raise Incompatible(
            'CLI_MISSING', 'Check --locate, then explicitly select the local CLI with --set-freehand.'
        )
    return path


def locations():
    # Suggestions only. Never search PATH, the worktree or its parents for executable code.
    roots = []
    for name, part in [
        ('LOCALAPPDATA', 'Programs/Freehand'),
        ('ProgramFiles', 'Freehand'),
        ('ProgramFiles(x86)', 'Freehand'),
    ]:
        if os.environ.get(name):
            roots.append(Path(os.environ[name]) / part)
    if os.name == 'nt':
        import winreg

        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(
                    hive, r'Software\Microsoft\Windows\CurrentVersion\App Paths\Freehand.exe'
                ) as key:
                    roots.append(Path(winreg.QueryValue(key, '').strip('"')).parent)
            except OSError:
                continue
    for root in roots:
        for sub in ('resources/freehand/freehand.exe', 'resources/bin/freehand.exe'):
            yield root / sub


def selected(home):
    pin = home / 'orca-bridge' / 'cli.json'
    try:
        return Path(read_json(pin)['executable'])
    except FileNotFoundError:
        return DEFAULT
    except (TypeError, KeyError, ValueError, OSError) as e:
        raise Incompatible('CLI_CONFIG', 'Invalid cli.json. Use --set-freehand to choose a trusted CLI.') from e


def locate(home):
    try:
        current = selected(home)
    except Incompatible:
        current = None
    paths = list(dict.fromkeys(x for x in (current, *locations()) if x and local_file(x)))
    return {'selected': str(current) if current else None, 'candidates': [str(x) for x in paths]}


def orca_file():
    root = Path(os.environ.get('LOCALAPPDATA') or (Path.home() / 'AppData/Local'))
    path = root / 'Programs/orca/resources/bin/orca.exe'
    return path if local_file(path) else None


def invoke(exe, args, home, timeout=8):
    # Never launch these probes from the project (which may contain conflicting program names).
    try:
        proc = subprocess.run(
            [str(exe), *args],
            cwd=exe.parent,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            env=child_env(home),
            check=True,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise Incompatible('PROBE_FAILED', f'{exe.name} {args[0]} did not complete successfully.') from exc
    return proc.stdout.decode('utf-8', 'replace')


def version(exe, home, name):
    value = invoke(exe, ['--version'], home).strip()
    pattern = r'freehand\s+' if name == 'freehand' else r'(?:orca\s+)?v?'
    match = re.fullmatch(pattern + r'(\d+\.\d+\.\d+(?:[+.-][\w.+-]+)?)', value, re.I)
    if not match:
        raise Incompatible('VERSION_UNKNOWN', f'Unexpected {name} version output.')
    return match[1]


def check_cli(exe, home):
    ver = version(exe, home, 'freehand')
    help_text = invoke(exe, ['--help'], home)
    options = set(re.findall(r'(?<!\S)(--?[A-Za-z][-A-Za-z]*)(?=[ ,\]\n]|$)', help_text))
    missing = [flag for flag in ('-p', *REQUIRED) if flag not in options]
    if missing or '-p -' not in ' '.join(help_text.split()):
        raise Incompatible('CLI_FLAGS', 'Missing CLI capabilities: ' + ', '.join(missing or ['-p -']))
    return ver


def configure(home, path, *, require_native=False):
    # This is the only operation which changes a CLI pin. The path must be supplied explicitly.
    exe = cli_file(path)
    ver = check_cli(exe, home)
    if require_native:
        from . import native

        if ver not in native.SUPPORTED or not native.runtime_path(exe):
            raise Incompatible('NATIVE_RUNTIME_UNSUPPORTED', 'Unsupported Freehand version or runtime layout.')
    save_json(home / 'orca-bridge' / 'cli.json', {'executable': str(exe)})
    return {'selected': str(exe), 'version': ver}


def stamp(exe):
    if exe is None:
        return None
    st = exe.stat()
    return [str(exe), st.st_size, st.st_mtime_ns]


def preflight(home, *, force=False, persist=True):
    """Probe once per installation change, not on every prompt or model listing."""
    exe, orca = cli_file(selected(home)), orca_file()
    cache = home / 'orca-bridge' / 'compatibility.json'
    key = {'bridge': VERSION, 'freehand': stamp(exe), 'orca': stamp(orca)}
    try:
        prev = read_json(cache)
        if not isinstance(prev, dict):
            prev = {}
    except (OSError, ValueError):
        prev = {}
    if not force and prev.get('key') == key and prev.get('freehand'):
        return exe, {**prev, 'cached': True}
    report = {'key': key, 'freehand': check_cli(exe, home), 'orca': None}
    if orca:
        try:
            report['orca'] = version(orca, home, 'orca')
        except Incompatible:
            # The external CLI is optional: a working Orca RPC caller may be on a different host.
            pass
    if persist:
        save_json(cache, report)
    return exe, {**report, 'cached': False}


def doctor(home, *, check_orca=False):
    report = {
        'ok': True,
        'bridge': VERSION,
        'packaged': bool(getattr(sys, 'frozen', False)),
        'paths': locate(home),
        'schemas': list(SUPPORT),
        'errors': [],
        'warnings': [],
    }
    try:
        _, meta = preflight(home, force=True, persist=False)
        report.update(freehand=meta['freehand'], orca=meta['orca'])
        if not meta['orca']:
            report['warnings'].append('ORCA_VERSION_UNKNOWN')
    except Incompatible as e:
        report['errors'].append(e.code)
    try:
        model = read_json(home / 'config.json')['model']
        if not isinstance(model, str) or not model.strip() or model.startswith('-'):
            raise ValueError
    except (OSError, TypeError, ValueError, KeyError):
        report['errors'].append('MODEL_CONFIG')
    if check_orca:
        exe = orca_file()
        if not exe:
            report['errors'].append('ORCA_CLI_MISSING')
        else:
            try:
                data = json.loads(invoke(exe, ['agent', 'models', '--agent', 'pi', '--json'], home, 25))
                models = data['result']['models']
                if not any(str(m['id']).startswith('freehand/') for m in models):
                    report['errors'].append('PI_ENTRY_CHANGED')
                else:
                    report['orcaModelDiscovery'] = True
            except (TypeError, ValueError, KeyError):
                report['errors'].append('ORCA_DISCOVERY_FAILED')
    report['ok'] = not report['errors']
    return report


def validate_event(ev, session_seen):
    """Accept only a proven schema. A startup error may precede the session header."""
    if not isinstance(ev, dict) or not isinstance(ev.get('type'), str):
        raise Incompatible('BAD_EVENT', 'Malformed Freehand event.')
    kind = ev['type']
    if kind == 'session':
        schema = ev.get('schema')
        if type(schema) is not int or schema not in SUPPORT:
            raise Incompatible(
                'UNSUPPORTED_SCHEMA', 'Unrecognized Freehand protocol; task will not be replayed.'
            )
        if (
            session_seen
            or type(ev.get('resumed')) is not bool
            or not isinstance(ev.get('id'), str)
            or not SID.fullmatch(ev['id'])
        ):
            raise Incompatible('SESSION_IDENTITY', 'Invalid or repeated Freehand session header.')
    elif not session_seen and not (kind == 'result' and ev.get('status') == 'error'):
        raise Incompatible('MISSING_HEADER', 'Expected a Freehand session before content.')
    if kind == 'text' and not isinstance(ev.get('delta'), str):
        raise Incompatible('BAD_EVENT', 'Missing text delta.')
    if kind in ('tool_start', 'tool_end') and not isinstance(ev.get('name'), str):
        raise Incompatible('BAD_EVENT', 'Missing tool name.')
    if kind == 'result':
        if not isinstance(ev.get('status'), str) or not isinstance(ev.get('summary') or '', str):
            raise Incompatible('BAD_EVENT', 'Missing result fields.')
        usage = ev.get('usage') or {}
        if not isinstance(usage, dict) or any(
            type(n) not in (int, float) for n in usage.values() if n is not None
        ):
            raise Incompatible('BAD_EVENT', 'Invalid usage counters.')
    return kind
