"""Experimental, side-by-side Rust build. Never installs or modifies the stable bridge."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
from build_windows import freeze, smoke
from build_launcher import write_release


def build(out):
    if os.name != 'nt' or sys.maxsize <= 2**32:
        sys.exit('Use Windows x64 and 64-bit Python 3.12.')
    if out.exists():
        sys.exit(f'Output already exists: {out}')
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='fh-rust-', dir=out.parent) as staging:
        tmp = Path(staging)
        folder = tmp / 'release'
        with (tmp / 'cargo.jsonl').open('wb') as messages:
            subprocess.run(
                ['cargo', 'build', '--locked', '--release', '--message-format=json-render-diagnostics'],
                cwd=BASE / 'rust',
                check=True,
                stdout=messages,
            )
        binary = next(
            Path(rec['executable'])
            for line in (tmp / 'cargo.jsonl').read_bytes().splitlines()
            if (rec := json.loads(line)).get('executable') and rec['target']['name'] == 'freehand-orca'
        )
        freeze(tmp, folder, 'FreehandRuntime', BASE / 'rust/adapter.py', single=False)
        exe = folder / 'FreehandOrca.exe'
        shutil.copy2(binary, exe)
        version = subprocess.check_output([exe, '--version'], text=True).strip()
        smoke(exe, version)
        # Confirm the frozen adapter can import fhbridge even when the CWD has no source tree.
        env = dict(os.environ, FREEHAND_HOME=str(tmp / 'smoke'))
        (tmp / 'smoke').mkdir()
        check = subprocess.check_output([exe, '--approvals', '--json'], env=env, cwd=tmp, timeout=12)
        if json.loads(check) != {'extensions': [], 'mcp': {}}:
            raise RuntimeError('Adapter smoke check failed')
        write_release(folder, version)
        folder.rename(out)
    print(f'Rust preview {version}: {out}. Keep FreehandRuntime next to FreehandOrca.exe.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dir', type=Path)
    build(parser.parse_args().dir.resolve())
