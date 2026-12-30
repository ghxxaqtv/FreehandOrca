"""Shared trust boundary for v1 and the Rust runtime adapter. No tools run here."""

import os

from . import compat, context, integrations
from .compat import read_json


def prepare(home, options, cwd, sid, fork, bridge_id, path, *, policy=None):
    policy = policy or home
    cfg = read_json(policy / 'config.json')
    trusted = not options.no_context_files and context.trust(cwd, cfg.get('projects', {}))
    if sid and not trusted:
        prior = read_json(home / 'sessions' / sid / 'config.json')
        if context.had_project_context(home / 'sessions' / sid, prior):
            raise compat.Incompatible(
                'TRUST_REVOKED',
                'Project is no longer trusted. Start a new chat without its prior instructions.',
            )
    if fork and not trusted:
        raise compat.Incompatible('TRUST_REVOKED', 'The target must still be trusted to import fork history.')
    return dict(
        instructions=context.supplements(options, cwd, trusted),
        trusted=trusted,
        noContext=options.no_context_files,
        noSkills=options.no_skills,
        bridgeId=bridge_id,
        bridgeFile=str(path),
        background=os.environ.get('ORCA_PI_BACKGROUND_WORK_DIR'),
        **integrations.options(options, policy, cwd, trusted),
    )
