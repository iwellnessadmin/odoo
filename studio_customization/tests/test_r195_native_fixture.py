# Test-only adaptation of the inputs required by the approved Studio views.
# The underlying native test names, cases, methods, assertions and tour steps remain unchanged.
import logging
import re
from functools import wraps
from odoo import Command
from odoo.tools import config
from odoo.tests import TransactionCase, tagged
from odoo.addons.sale_management.tests import test_sale_order as _sale_order
from odoo.addons.sale_management.tests import test_sale_order_template as _sale_template
from odoo.addons.sale_management.tests import test_sale_ui as _sale_ui
_logger=logging.getLogger(__name__)
_DEV_RE=r'iwellness-iw-cfg-r194-cod-concurrency-20261228-[0-9]+'
_FIXTURE='R195 NATIVE TEST FIXTURE - ROLLBACK'

def _admit(env):
    assert config['test_enable'] and re.fullmatch(_DEV_RE,env.cr.dbname), 'R195 fixture may run only in the isolated native Build test database'

def _fixture(owner):
    env=owner.env
    _admit(env)
    chan=env['x_sales_channel'].sudo().create({'x_name':_FIXTURE})
    cust=env.ref('studio_customization.contact_role_customer')
    defaults=env['ir.default'].sudo()
    defaults.set('sale.order','x_sales_channel_id',chan.id)
    defaults.set('res.partner','x_studio_contact_group',[Command.set(cust.ids)])
    env.flush_all()
    sale_default=env['sale.order'].with_user(env.ref('base.user_admin')).default_get(['x_sales_channel_id'])
    assert sale_default.get('x_sales_channel_id')==chan.id, sale_default
    _logger.info('R195_NATIVE_INPUT_FIXTURE %s: added required channel and customer role IN CLASS TEST TRANSACTION',owner.__name__)

def _wrap(cls):
    # Preserve upstream class setup and every native assertion. This adapter adds
    # legitimate configuration-specific synthetic inputs only in test cursors.
    if getattr(cls,'_r195_fixture_wrapped',False):return
    original=cls.setUpClass.__func__
    @classmethod
    @wraps(original)
    def setup(owner):
        original(owner)
        _fixture(owner)
    cls.setUpClass=setup
    cls._r195_fixture_wrapped=True

# Native loader imports this module only during test-enabled builds.
for cls in (_sale_order.TestSaleOrder,_sale_template.TestSaleOrderTemplate,_sale_ui.TestUi,_sale_ui.TestSaleFlowTourPostInstall):_wrap(cls)

@tagged('post_install','-at_install')
class TestR195FixtureIsolation(TransactionCase):
    def test_r195_fixture_transaction_does_not_leak(self):
        _admit(self.env)
        self.assertFalse(self.env['x_sales_channel'].sudo().search_count([('x_name','=',_FIXTURE)]))
        self.assertFalse(self.env['sale.order']._iw_ds_active_scope())
        # The business field stays required in the original Studio source and UI.
        self.assertIn('x_sales_channel_id',self.env['sale.order']._fields)
        self.assertIn('x_studio_contact_group',self.env['res.partner']._fields)
