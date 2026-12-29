"""Build an offline, movable version store; never edits the current installation."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

BASE = Path(__file__).resolve().parent
EXE = 'FreehandOrca.exe'


def digest(file):
    with file.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def write_release(root, version):
    """Run only on a trusted build *before* distribution. Import never regenerates hashes."""
    exe = root / EXE
    files = [exe, *(p for p in (root / 'FreehandRuntime').rglob('*') if p.is_file())]
    assert (root / 'FreehandRuntime/FreehandRuntime.exe').is_file()
    contents = {p.relative_to(root).as_posix(): digest(p) for p in sorted(files)}
    metadata = dict(
        name='FreehandOrca', version=version, platform='win-x64', file=EXE, sha256=contents[EXE], files=contents
    )
    with (root / 'release.json').open('x', encoding='utf8', newline='\n') as out:
        json.dump(metadata, out, ensure_ascii=False, indent=2)
        out.write('\n')


def build(target, stable, candidate):
    if target.exists():
        raise FileExistsError(target)
    for path in (stable, candidate):
        if not (path / 'release.json').is_file():
            raise FileNotFoundError(path / 'release.json')
    result = subprocess.run(
        ['cargo', 'build', '--locked', '--release', '--message-format=json-render-diagnostics'],
        cwd=BASE / 'launcher',
        check=True,
        stdout=subprocess.PIPE,
    )
    launcher = next(
        Path(row['executable'])
        for line in result.stdout.splitlines()
        if (row := json.loads(line)).get('executable') and row['target']['name'] == 'freehand-orca-launcher'
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='fh-manager-', dir=target.parent) as d:
        staging = Path(d) / 'FreehandOrca'
        staging.mkdir()
        exe = staging / EXE
        shutil.copy2(launcher, exe)
        for src in (stable, candidate):
            subprocess.run([exe, 'deploy', src, '--json'], check=True, timeout=150)
        subprocess.run([exe, 'verify', '--json'], check=True, timeout=80)
        staging.rename(target)
    print('Staged', target)


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('output', type=Path)
    ap.add_argument('--stable', type=Path, default=BASE / 'dist/v1.5.0')
    ap.add_argument('--candidate', type=Path, default=BASE / 'dist/v2.0.0-alpha.1')
    args = ap.parse_args()
    build(args.output.resolve(), args.stable.resolve(), args.candidate.resolve())
