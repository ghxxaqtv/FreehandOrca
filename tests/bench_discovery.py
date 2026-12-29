"""Compare process creation -> first complete Pi model response; no user settings or model calls."""

import argparse
import json
import os
from pathlib import Path
import statistics
import subprocess
import tempfile
import time


def probe(exe, cwd):
    env = dict(os.environ, FREEHAND_HOME=str(cwd))
    then = time.perf_counter_ns()
    p = subprocess.Popen(
        [exe, '--mode', 'rpc', '--no-session', '--no-mcp', '--no-tools'],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        cwd=cwd,
        env=env,
    )
    with p:
        p.stdin.write(b'{"type":"get_available_models","id":"probe"}\n')
        p.stdin.flush()
        row = p.stdout.readline()
        ms = (time.perf_counter_ns() - then) / 1e6
        p.stdin.close()
        assert p.wait(15) == 0
        assert json.loads(row)['data']['models'][0]['id'] == 'benchmark'
        return ms


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('exe', type=Path, nargs='+')
    parser.add_argument('--samples', type=int, default=7)
    args = parser.parse_args()
    samples = {x.resolve(): [] for x in args.exe}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        (root / 'config.json').write_text('{"model":"benchmark"}')
        for i in range(1 + args.samples):
            for binary in list(samples) if i % 2 else reversed(samples):
                val = probe(binary, root)
                if i:
                    samples[binary].append(val)
        assert [f.name for f in root.iterdir()] == ['config.json']
    for exe, results in samples.items():
        print(
            f'{exe}: n={len(results)}, median={statistics.median(results):.1f} ms; range {min(results):.1f}..{max(results):.1f} ms'
        )
