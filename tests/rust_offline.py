"""Run the original offline RPC suite with a test-only runtime. Never modify a release directory."""

import argparse
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / 'tests'))
from build_windows import freeze
import test_bridge
from rust_slot import raw_binary


class Offline(test_bridge.BridgeTests):
    def command(self, *args, folder=None):
        spec = super().command(*args, folder=folder)
        spec['args'] = [str(binary), '--mode', 'rpc', *args]
        return spec


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('rust', type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as root:
        tmp = Path(root).resolve()
        out = tmp / 'fixture'
        freeze(tmp, out, 'FreehandRuntime', BASE / 'tests/fake_freehand.py', single=False)
        binary = out / 'FreehandOrca.exe'
        shutil.copy2(raw_binary(args.rust.resolve()), binary)
        unittest.main(argv=[sys.argv[0]], verbosity=2)
