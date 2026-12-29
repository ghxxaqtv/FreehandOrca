"""Deterministic Freehand schema-1 fixture. No network or model use."""

from pathlib import Path
import json, os, sys, time, uuid


def emit(**fields):
    sys.stdout.buffer.write((json.dumps(fields) + '\n').encode())
    sys.stdout.buffer.flush()


def option(name):
    return sys.argv[sys.argv.index(name) + 1]


ipc = sys.argv[1:] == ['--ipc']
if ipc:
    # Only the disposable fixture in rust_offline.py speaks both the old CLI and the new IPC.
    header = json.loads(sys.stdin.buffer.readline())
    assert header['op'] == 'prepare' and header['protocol'] == 1
    emit(type='accepted', protocol=1, trusted=False, skipped=[])
    frame = json.loads(sys.stdin.buffer.readline())
    assert frame['op'] == 'start'
    emit(type='worker_ready')
    sys.argv = [sys.argv[0], '-p', '-', '--json', '--model', header['model'], '--effort', header['level']]
    if header['sid']:
        sys.argv += ['--resume', header['sid']]

assert option('-p') == '-' and '--json' in sys.argv
assert not any(k.startswith(('PI_', 'ORCA_PI_', 'FREEHAND_SESSION')) for k in os.environ)
assert not any(s in sys.argv for s in ['--extension', '--append-system-prompt', '--skill'])
home = Path(os.environ['FREEHAND_HOME'])
text = frame['text'] if ipc else sys.stdin.buffer.read().decode('utf-8')
resume = '--resume' in sys.argv
sid = option('--resume') if resume else '20261229-000000-' + uuid.uuid4().hex[:6]
root = home / 'sessions' / sid
if not resume:
    root.mkdir(parents=True)
    (root / 'config.json').write_text(json.dumps({'workdir': str(Path.cwd())}), encoding='utf8')
record = root / 'inputs.jsonl'
with record.open('a', encoding='utf8') as out:
    print(json.dumps({'text': text, 'args': sys.argv[1:]}), file=out)
turn = len(record.read_bytes().splitlines())
emit(
    type='session',
    schema=2 if text == 'future-schema' else 1,
    resumed=resume,
    id=sid,
    path=str(root),
    version='test',
)
emit(type='model_call', turn=turn)
if text == 'pause':
    if ipc:
        assert json.loads(sys.stdin.buffer.readline())['op'] == 'abort'
        emit(type='result', status='interrupted', summary='Stopped')
        sys.exit(0)
    time.sleep(80)
if text == 'broken':
    sys.exit(0)
if text == 'fail':
    emit(type='result', status='error', summary='Fixture failure')
    sys.exit(1)
if text.startswith('tool'):
    emit(type='text', delta='Checking. ')
    emit(type='tool_start', name='bash', args={'command': 'NOT_FOR_MIRROR', 'description': 'Test tool'})
    emit(type='tool_end', name='bash', result='HIDDEN_DATA\n[exit 0, 0.1s]')
    emit(type='model_call', turn=turn + 1)
summary = f'BRIDGE_{turn}_OK'
if text != 'summary-only':
    emit(type='text', delta=summary[:4])
    emit(type='text', delta=summary[4:])
emit(
    type='result',
    status='replied' if resume else 'done',
    summary=summary,
    session=str(root),
    model=option('--model'),
    usage={
        'input_tokens': 10 * turn,
        'cached_tokens': 2 * turn,
        'output_tokens': turn * 2,
        'cost_usd': turn * 0.01,
        'model_calls': turn,
        'tool_calls': 0,
    },
)
