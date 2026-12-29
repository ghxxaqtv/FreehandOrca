"""Exercise a real .exe in a throw-away dir. Never writes to the user's installation."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def check(candidate, legacy=None, previous=None):
    with tempfile.TemporaryDirectory(prefix='fh-升级 test ') as tmp:
        root = Path(tmp).resolve()
        target = root / 'install'
        home = root / 'home'
        home.mkdir()
        (home / 'config.json').write_text('{"model":"fixture"}', encoding='utf8')
        env = dict(os.environ, FREEHAND_HOME=str(home))

        def run(path, *args):
            p = subprocess.run([path, *args, '--json'], cwd=root, env=env, timeout=45, capture_output=True)
            result = json.loads(p.stdout)
            assert p.returncode == 0 and result['ok'], result
            return result

        if legacy:
            target.mkdir()
            for name in ['FreehandOrca.exe', 'freehand_pi.py']:
                shutil.copy2(legacy / name, target / name)
        if previous:
            run(previous, '--deploy-to', target)
        exe = target / 'FreehandOrca.exe'
        before = {p.name: p.read_bytes() for p in target.glob('*') if p.is_file()}
        result = run(candidate, '--deploy-to', target)
        assert result['action'] == 'deployed' and exe.read_bytes() == candidate.read_bytes()
        print('Deployment:', result['active']['version'])
        assert run(candidate, '--status-at', target)['active'] == result['active']
        assert run(candidate, '--deploy-to', target)['action'] == 'unchanged'
        if before:
            rollback = run(candidate, '--rollback-at', target)
            assert rollback['action'] == 'rolled-back'
            assert before == {p.name: p.read_bytes() for p in target.glob('*') if p.is_file()}
            print('Restored exactly:', rollback['active']['version'])
        assert not (home / 'sessions').exists()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('candidate', type=Path)
    g = parser.add_mutually_exclusive_group()
    g.add_argument('--legacy-dir', type=Path)
    g.add_argument('--previous', type=Path)
    a = parser.parse_args()
    check(a.candidate.resolve(), a.legacy_dir, a.previous.resolve() if a.previous else None)
