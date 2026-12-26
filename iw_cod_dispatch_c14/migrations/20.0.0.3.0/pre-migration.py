def migrate(cr, version):
    # Do not carry a prior Development-only pilot or approval snapshot to R15.
    # A separate reviewed upgrade/migration is required; clean install only.
    raise RuntimeError('R15 COD candidate does not authorize upgrade of existing installations.')
