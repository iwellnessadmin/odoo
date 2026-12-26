from . import models

import re

def guard_isolated(env):
    if not re.fullmatch(r'iwellness-iw-cfg-release-(?:c11-clean-20261223|c37-fresh-20261224|c56-pos-20261224|c66-warnings-20261225|c73-department-20261225|c78-security-20261226)-[0-9]+', env.cr.dbname):
        raise RuntimeError('C11/C37/C56/C66/C73/C78 DEVELOPMENT REHEARSAL ONLY; do not install elsewhere')
