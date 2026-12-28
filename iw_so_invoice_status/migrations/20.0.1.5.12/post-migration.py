# Exact target-like upgrade from released provider .5.6. Source not permission to deploy MAIN.
import re
DEV_RE=r'iwellness-iw-cfg-r194-cod-concurrency-20261228-[0-9]+'
MAIN='iwellness-main-39657594'
PREFIX='iw_posted_delivery.'
def migrate(cr,version):
    if (cr.dbname!=MAIN and not re.fullmatch(DEV_RE,cr.dbname)) or version!='20.0.1.5.6':
        raise RuntimeError('R195 exact released provider upgrade preimage required.')
    cr.execute("SELECT 1 FROM ir_config_parameter WHERE left(key,length(%s))=%s LIMIT 1",(PREFIX,PREFIX))
    if cr.fetchone():raise RuntimeError('R195 requires no dispatch marker or legacy scope.')
    for table in ('sale_order','account_move','account_payment','stock_picking','stock_move','payment_transaction','payment_token'):
        cr.execute('SELECT to_regclass(%s)',(table,))
        if cr.fetchone()[0] is not None:
            cr.execute('SELECT 1 FROM '+table+' LIMIT 1')
            if cr.fetchone():raise RuntimeError('R195 requires empty business history: '+table)
    cr.execute("SELECT state FROM ir_module_module WHERE name='iw_cod_dispatch_c14'")
    if cr.fetchall() not in ([],[('uninstalled',)]):raise RuntimeError('R195 requires serial provider before companion.')
