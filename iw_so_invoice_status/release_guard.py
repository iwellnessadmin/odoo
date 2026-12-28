# R195 controlled source candidate. No marker or record created.
import re
DEV_RE=r'iwellness-iw-cfg-r194-cod-concurrency-20261228-[0-9]+'
MAIN='iwellness-main-39657594'
PROVIDER='20.0.1.5.12'
COMPANION='20.0.0.4.3'
PAIR_PROVIDER='r195_release_provider_pair_v1'
PAIR_COMPANION='r195_release_companion_pair_v1'
PREFIX='iw_posted_delivery.'
def _dev(cr):return bool(re.fullmatch(DEV_RE,cr.dbname))
def _empty(cr):
    cr.execute("SELECT 1 FROM ir_config_parameter WHERE left(key,length(%s))=%s LIMIT 1",(PREFIX,PREFIX))
    if cr.fetchone():raise RuntimeError('R195 requires absent dispatch marker and legacy settings.')
    for table in ('sale_order','account_move','account_payment','stock_picking','stock_move','payment_transaction','payment_token'):
        # Payment module is not a hard dependency of the provider; absent table is safely empty.
        cr.execute('SELECT to_regclass(%s)',(table,))
        if cr.fetchone()[0] is not None:
            cr.execute('SELECT 1 FROM '+table+' LIMIT 1')
            if cr.fetchone():raise RuntimeError('R195 requires empty business history: '+table)
def _provider_state(cr):
    cr.execute("SELECT state,latest_version FROM ir_module_module WHERE name='iw_so_invoice_status'")
    return cr.fetchall()
def guard_r195_provider_fresh(env):
    cr=env.cr
    if not _dev(cr):raise RuntimeError('R195 provider fresh installs limited to exact disposable Development branch.')
    _empty(cr)
    cr.execute("SELECT state FROM ir_module_module WHERE name='studio_customization'")
    if cr.fetchall()!=[('installed',)]:raise RuntimeError('R195 approved Studio schema must be installed first.')
    # In an ordered graph the companion may be marked to install but not installed or active.
    cr.execute("SELECT state FROM ir_module_module WHERE name='iw_cod_dispatch_c14'")
    if cr.fetchall() not in ([], [('uninstalled',)], [('to install',)]):raise RuntimeError('R195 provider before companion required.')
def guard_r195_provider_fresh_post(env):
    guard_r195_provider_fresh(env)
    if env['sale.order']._iw_r36_provider_contract()!=PAIR_PROVIDER:raise RuntimeError('R195 provider runtime mismatch.')
