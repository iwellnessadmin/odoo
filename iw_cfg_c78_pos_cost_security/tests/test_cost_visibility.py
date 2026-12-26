import uuid
from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

@tagged("post_install", "-at_install")
class TestCostVisibility(TransactionCase):
    def test_cashier_cost_fields(self):
        E = self.env
        group = E.ref("base.group_user") | E.ref("point_of_sale.group_pos_user")
        user = E["res.users"].with_context(
            tracking_disable=True, no_reset_password=True, mail_create_nosubscribe=True
        ).create({
            "name": "C78 test cashier",
            "login": "c78-" + uuid.uuid4().hex + "@isolated.invalid",
            "email": False,
            "company_id": E.company.id,
            "company_ids": [Command.set(E.company.ids)],
            "group_ids": [Command.set(group.ids)],
        })
        self.assertFalse(user.has_groups("base.group_system,account.group_account_manager"))
        p = E["product.product"].sudo().create({
            "name": "C78 test product", "type": "consu", "standard_price": 13,
            "list_price": 50, "available_in_pos": True, "company_id": E.company.id,
        })
        for product in (p, p.product_tmpl_id):
            self.assertEqual(product.sudo().standard_price, 13)
            ordinary = product.with_user(user)
            self.assertEqual(ordinary.read(["list_price"])[0]["list_price"], 50)
            self.assertNotIn("standard_price", ordinary.fields_get(["standard_price"]))
            with self.assertRaises(AccessError):
                ordinary.read(["standard_price"])
            with self.assertRaises((AccessError, UserError)):
                ordinary.export_data(["standard_price"])
            with self.assertRaises(AccessError):
                ordinary.search_count([("id", "=", product.id), ("standard_price", "=", 13)])
            with self.assertRaises(AccessError):
                ordinary.write({"standard_price": 19})
