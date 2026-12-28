# R195 candidate: strict provider-first and no operational activation.
from odoo.addons.iw_so_invoice_status.release_guard import (_dev,_empty,_provider_state,MAIN,PROVIDER,COMPANION,PAIR_PROVIDER,PAIR_COMPANION)
def _guard(env,post=False):
    cr=env.cr
    if cr.dbname!=MAIN and not _dev(cr):raise RuntimeError('R195 exact target or isolated Development branch required.')
    _empty(cr)
    if _provider_state(cr)!=[('installed',PROVIDER)]:raise RuntimeError('R195 requires exact provider installed before companion.')
    if env['sale.order']._iw_r36_provider_contract()!=PAIR_PROVIDER:raise RuntimeError('R195 provider runtime mismatch.')
    if post and env['sale.order']._iw_r15_cod_scope_contract()!=PAIR_COMPANION:raise RuntimeError('R195 companion runtime mismatch.')
def guard_r195_companion_pre_init(env):_guard(env)
def guard_r195_companion_post_init(env):_guard(env,post=True)
