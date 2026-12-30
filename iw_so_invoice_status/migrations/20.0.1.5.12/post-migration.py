# Exact target-like upgrade from released provider .5.6. Source not permission to deploy MAIN.
import os
import re
DEV_RE=r'iwellness-iw-cfg-r194-cod-concurrency-20261228-[0-9]+'
MAIN='iwellness-main-39657594'
PREFIX='iw_posted_delivery.'
# Odoo.sh automatically upgrades a temporary MAIN database before promoting it.
# Only the observed platform MAIN naming, environment, version and exact stable
# configuration preimage are admitted. No generic database or wildcard staging.
MAIN_CLONE_RE=r'iwellness-main-[0-9]+'
MAIN_CONFIG={
    'product_template':(16,'bb87e5f2cc1fae1274656db633fddce2'),
    'mrp_bom':(3,'02d6c74255f8510fe79bdfad29a76193'),
    'mrp_bom_line':(8,'cf486e41e5e8ffd07b26da3b2697f4e3'),
    'product_pricelist':(6,'9e28458fec7452e9ef1fa37b32fea99e'),
    'product_pricelist_item':(7,'9eb713f4cc21d6a1c512a7651b257e3d'),
}
def _target(cr):
    if cr.dbname==MAIN or re.fullmatch(DEV_RE,cr.dbname):
        return True
    if not re.fullmatch(MAIN_CLONE_RE,cr.dbname):
        return False
    if (os.environ.get('PGDATABASE')!=cr.dbname or
        os.environ.get('ODOO_VERSION')!='20.0' or
        os.environ.get('ODOO_STAGE') not in ('production','dummy')):
        return False
    for table, expected in MAIN_CONFIG.items():
        cr.execute("SELECT count(*),md5(coalesce(string_agg(md5(to_jsonb(t)::text),'' ORDER BY id),'')) FROM public."+table+" t")
        if cr.fetchone()!=expected:
            return False
    return True

def migrate(cr,version):
    if version!='20.0.1.5.6' or not _target(cr):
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
