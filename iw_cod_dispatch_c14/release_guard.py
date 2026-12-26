import re

# Candidate build only. No wildcard across release branches, and no DB context
# supplied by the caller. This is an install fence, NOT an activation authority.
_R15_DATABASE = re.compile(
    r'iwellness-iw-cfg-release-r15-direct-sales-20261226-[0-9]+'
)
_SCOPE_PREFIX = 'iw_posted_delivery.'


def guard_isolated_inactive(env):
    cr = env.cr
    if not _R15_DATABASE.fullmatch(cr.dbname or ''):
        raise RuntimeError('R15 Direct Sales COD candidate is isolated-build only.')
    # Provider is a required dependency. Require no carried pilot/rollout/payment
    # configuration, before AND after installation. Do not seed it here.
    # Exact prefix comparison avoids LIKE wildcard interpretation of underscores.
    cr.execute(
        'SELECT 1 FROM ir_config_parameter '
        'WHERE LEFT(key, length(%s)) = %s LIMIT 1',
        (_SCOPE_PREFIX, _SCOPE_PREFIX),
    )
    if cr.fetchone():
        raise RuntimeError('R15 COD fresh install requires inactive dispatch configuration.')
