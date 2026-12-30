"""One disposable native Freehand worker, with no Pi RPC or journal implementation."""

import argparse
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

if not getattr(sys, 'frozen', False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fhbridge import VERSION, accounts, compat, context, diagnostics, integrations, native, plan

HOME = Path(os.environ.get('FREEHAND_HOME') or Path.home() / '.freehand').resolve()
ROOT = HOME / 'orca-bridge' / 'sessions'


def request():
    return json.loads(sys.stdin.buffer.readline())


def worker():
    # All permissions are derived locally; the Rust host cannot assert a grant in its JSON.
    meta = request()
    cwd = Path.cwd().resolve()
    base = Path(meta.get('base', HOME)).resolve()
    key = meta.get('account')
    if key is not None:
        if accounts.folder(base, {'key': key}) != HOME:
            raise compat.Incompatible('BAD_ACCOUNT_HOME', 'Invalid account directory')
    elif base != HOME:
        raise compat.Incompatible('BAD_ACCOUNT_HOME', 'Unregistered account directory')
    if meta['op'] == 'fork':
        cfg = compat.read_json(base / 'config.json')
        if key:
            accounts.named(base, HOME, key, compat.read_json(HOME / 'config.json')['model'])
        data = context.fork_context(
            meta['path'], ROOT, cwd, cfg.get('projects'), 'freehand.orca.v1', account=key
        )
        native.emit('fork', data=data)
        return
    if meta['op'] == 'check':
        if key:
            accounts.named(base, HOME, key, compat.read_json(HOME / 'config.json')['model'])
        if meta.get('trusted', True) and not context.report(base, cwd)['projectInstructions']:
            raise compat.Incompatible('TRUST_REVOKED', 'Project no longer trusted.')
        native.emit('ok')
        return
    if meta['op'] != 'prepare' or meta['protocol'] != 1:
        raise ValueError('Wrong adapter protocol')
    exe, info = compat.preflight(HOME)
    if info['freehand'] not in native.SUPPORTED or not native.runtime_path(exe):
        raise compat.Incompatible('NATIVE_RUNTIME_UNSUPPORTED', 'Use the stable version for limited CLI mode.')
    sid = meta['sid']
    if sid is not None and not compat.SID.fullmatch(sid):
        raise ValueError('Invalid session ID')
    owner = accounts.check_turn(base, HOME, meta)
    opts = SimpleNamespace(**meta['options'])
    features = plan.prepare(HOME, opts, cwd, sid, meta['fork'], meta['id'], meta['file'], policy=base)
    # Keep extension settings available for authorization, but not in the harness environment.
    clean = compat.child_env(HOME)
    for variable in set(os.environ) - clean.keys():
        del os.environ[variable]
    os.environ.update(clean)
    native.emit('accepted', protocol=1, trusted=features['trusted'], skipped=features['skippedMcp'])
    # No user content is transferred before preflight and no retries occur across this boundary.
    item = request()
    if item.get('op') != 'start':
        return
    req = dict(
        **features,
        policy=base,
        account=key,
        owner=owner,
        ticketProtocol=True,
        sid=sid,
        model=meta['model'],
        level=meta['level'],
        fork=meta['fork'],
        text=item['text'],
        images=item['images'],
    )
    native.emit('worker_ready')
    try:
        native.hosted(HOME, req)
    except Exception as err:
        code = getattr(err, 'code', type(err).__name__)
        diagnostics.log(HOME, 'TURN_FAILED')
        native.emit('result', status='error', summary='Freehand native adapter: ' + code)
        if os.environ.get('FH_BRIDGE_TEST_TRACE') == '1':
            import traceback

            traceback.print_exc()
        return 1


def manage():
    if sys.argv[1:2] == ['account']:
        return accounts.manage(HOME, sys.argv[2:])
    parser = argparse.ArgumentParser(allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group(required=True)
    for flag in ('doctor', 'orca-trust', 'approvals', 'diagnostics', 'locate'):
        modes.add_argument('--' + flag, action='store_true')
    for flag in ('approve-extension', 'approve-mcp', 'revoke', 'check-project', 'set-freehand'):
        modes.add_argument('--' + flag, type=Path)
    parser.add_argument('--server')
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--check-orca', action='store_true')
    args = parser.parse_args()
    if args.doctor:
        report = compat.doctor(HOME, check_orca=args.check_orca)
        report.update(adapter=VERSION, orcaProjectTrust=context.orca_trust.catalog().state)
        if report['ok'] and (
            report.get('freehand') not in native.SUPPORTED or not native.runtime_path(compat.selected(HOME))
        ):
            report['ok'] = False
            report['errors'].append('NATIVE_RUNTIME_UNSUPPORTED')
        return report
    if args.orca_trust:
        return context.orca_report(HOME)
    if args.check_project:
        return context.report(HOME, args.check_project)
    if args.diagnostics:
        return diagnostics.recent(HOME)
    if args.locate:
        return compat.locate(HOME)
    if args.set_freehand is not None:
        return compat.configure(HOME, args.set_freehand, require_native=True)
    return integrations.approve(HOME, args)


def main():
    compat.prepare_process()
    if sys.argv[1:] == ['--ipc']:
        try:
            sys.exit(worker() or 0)
        except Exception as exc:
            native.emit('denied', code=getattr(exc, 'code', type(exc).__name__))
            sys.exit(1)
    try:
        result = manage()
    except (OSError, ValueError, TypeError, KeyError, ImportError) as exc:
        result = {'ok': False, 'errors': [getattr(exc, 'code', 'IO_FAILED')]}
    print(json.dumps(result, ensure_ascii=True))
    sys.exit(0 if result.get('ok', True) else 1)


if __name__ == '__main__':
    main()
