"""Bounded, best-effort diagnostic events. No prompts, model outputs, paths or exceptions."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re

from . import VERSION

LIMIT = 64 * 1024
DAYS = 7


def path_for(home, day):
    return home / 'orca-bridge' / 'diagnostics' / (day.isoformat() + '.log')


def log(home: Path, code: str):
    if not re.fullmatch(r'[A-Z_]{2,48}', code):
        return
    try:
        now = datetime.now(timezone.utc)
        path = path_for(home, now.date())
        if path.resolve() != path:
            return
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not path.exists():
            cutoff = path_for(home, now.date() - timedelta(days=DAYS - 1)).name
            for item in path.parent.glob('????-??-??.log'):
                if re.fullmatch(r'\d{4}-\d\d-\d\d\.log', item.name) and item.name < cutoff:
                    item.unlink(missing_ok=True)
        row = {'time': now.isoformat(timespec='seconds'), 'version': VERSION, 'event': code}
        data = (json.dumps(row) + '\n').encode('ascii')
        with path.open('ab') as out:
            if os.fstat(out.fileno()).st_size + len(data) <= LIMIT:
                out.write(data)
    except OSError:
        pass  # Diagnostics must not prevent a turn from settling.


def recent(home):
    day = datetime.now(timezone.utc).date()
    result = []
    for age in range(DAYS - 1, -1, -1):
        path = path_for(home, day - timedelta(days=age))
        if not path.is_file() or path.resolve() != path:
            continue
        with path.open('rb') as src:
            for raw in src.read(LIMIT).splitlines():
                try:
                    row = json.loads(raw)
                    if re.fullmatch(r'[A-Z_]{2,48}', row['event']) and re.fullmatch(
                        r'\d+\.\d+\.\d+', row['version']
                    ):
                        result.append(
                            dict(
                                time=datetime.fromisoformat(row['time']).isoformat(),
                                event=row['event'],
                                version=row['version'],
                            )
                        )
                except (KeyError, TypeError, ValueError):
                    continue
    return {'events': result[-50:]}
