from . import models

import re

def guard_isolated(env):
    if not re.fullmatch(r'iwellness-iw-cfg-release-c11-clean-20261223-[0-9]+', env.cr.dbname):
        raise RuntimeError('C11 DEVELOPMENT REHEARSAL ONLY; do not install elsewhere')
