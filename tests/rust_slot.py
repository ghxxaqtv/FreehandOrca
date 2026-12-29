"""Select the actual bridge, not the router, for tests that deliberately strip its adapter."""

import json
from pathlib import Path


def raw_binary(exe: Path) -> Path:
    index = exe.parent / 'active.json'
    if not index.exists():
        return exe
    base = exe.parent / 'versions'
    active = json.loads(index.read_bytes())['active']
    slot = (base / active).resolve()
    assert slot.parent == base and active.startswith('v2.')
    return slot / 'FreehandOrca.exe'
