from odoo import Command
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tests.common import new_test_user
from odoo.tools import html2plaintext


@tagged("post_install", "-at_install", "iw_oc02")
class TestOrderAttribution(AccountTestInvoicingCommon):
    @classmethod
    def get_default_groups(cls):
        groups = super().get_default_groups()
        # Native ProductCommon creates delegated product templates during setup.
        # Authorize the synthetic setup actor only; business actors below keep
        # their original explicit groups. No production user or ACL changes.
        role = cls.env.ref('iw_cfg_c34_uom_guard.group_product_master_uom', raise_if_not_found=False)
        return groups | role if role else groups

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.company_data["company"]
        common = dict(company_id=cls.company.id, company_ids=[Command.set(cls.company.ids)])
        cls.administrator = new_test_user(
            cls.env, login="iw_oc02_admin",
            groups="base.group_system,sales_team.group_sale_manager,account.group_account_manager",
            **common,
        )
        cls.creator = new_test_user(
            cls.env, login="iw_oc02_creator", groups="sales_team.group_sale_salesman", **common
        )
        cls.owner = new_test_user(
            cls.env, login="iw_oc02_owner",
            groups="sales_team.group_sale_salesman,account.group_account_readonly", **common
        )
        cls.customer_master = new_test_user(
            cls.env, login="iw_oc02_master",
            groups="sales_team.group_sale_salesman_all_leads,base.group_partner_manager,iw_so_invoice_status.group_customer_master",
            **common,
        )
        cls.sales_manager = new_test_user(
            cls.env, login="iw_oc02_sales_manager",
            groups="sales_team.group_sale_manager,base.group_partner_manager", **common,
        )
        cls.customer = cls.env["res.partner"].with_user(cls.administrator).create({
            "name": "OC02 synthetic customer", "company_id": cls.company.id, "user_id": cls.owner.id,
        })
        cls.product = cls.env["product.product"].create({
            "name": "OC02 synthetic service", "type": "service", "list_price": 100,
            "property_account_income_id": cls.company_data["default_account_revenue"].id,
        })

    def _make_quotation(self):
        return self.env["sale.order"].with_user(self.administrator).with_company(self.company).create({
            "partner_id": self.customer.id, "user_id": self.creator.id,
            "order_line": [
                Command.create({"product_id": self.product.id, "product_uom_qty": 1, "price_unit": 100}),
                Command.create({"product_id": self.product.id, "product_uom_qty": 1, "price_unit": 200}),
            ],
        })

    def _make_order_and_two_invoices(self):
        order = self._make_quotation()
        order.action_confirm()
        self.assertEqual(order.state, "sale")
        moves = self.env["account.move"].with_user(self.administrator).with_company(self.company)
        for sale_line in order.order_line:
            moves |= moves.create({
                "move_type": "out_invoice", "partner_id": self.customer.id,
                "invoice_user_id": self.owner.id,
                "invoice_line_ids": [Command.create({
                    "product_id": self.product.id, "price_unit": sale_line.price_unit,
                    "tax_ids": [Command.clear()], "sale_line_ids": [Command.link(sale_line.id)],
                })],
            })
        return order, moves

    def _handoff(self, document, actor, creator):
        wizard_action = document.with_user(actor).action_iw_change_creator()
        wizard = self.env["iw.creator.edit"].with_user(actor).browse(wizard_action["res_id"])
        wizard.creator_id = creator
        wizard.action_apply()

    def test_quotation_owner_handoff_is_field_only_and_tracked(self):
        order = self._make_quotation()
        self.assertEqual(order.state, "draft")
        self.assertFalse(order.invoice_ids)
        self.assertEqual(order.iw_order_creator_id, self.administrator)
        self.assertEqual(order.create_uid, self.administrator)
        with self.assertRaises(AccessError):
            order.with_user(self.owner).write({"client_order_ref": "No general write access"})
        self.env.cr.precommit.run()
        previous_messages = order.sudo().message_ids
        owner_order = order.with_user(self.owner)
        self.assertTrue(owner_order.iw_can_change_order_creator)
        owner_order.action_iw_set_order_creator(self.owner.id)
        self.assertEqual(order.iw_order_creator_id, self.owner)
        self.assertEqual(order.user_id, self.creator)
        self.assertEqual(order.create_uid, self.administrator)
        self.assertEqual(order.write_uid, self.owner)
        self.env.cr.precommit.run()
        messages = (order.sudo().message_ids - previous_messages).filtered(
            lambda message: message.message_type == "tracking" and message.author_id == self.owner.partner_id
        )
        expected = ("Order Creator", self.administrator.name, self.owner.name)
        self.assertTrue(any(all(value in html2plaintext(message.body) for value in expected) for message in messages))

    def test_two_invoices_lock_until_both_have_reset(self):
        order, moves = self._make_order_and_two_invoices()
        first, second = moves
        self.assertFalse(order.with_user(self.owner).has_access("write"))
        original_creator = order.create_uid
        self._handoff(first, self.owner, self.owner)
        self.assertEqual(order.iw_order_creator_id, self.owner)
        self.assertEqual(order.user_id, self.creator)
        self.assertEqual(order.create_uid, original_creator)

        first.action_post()
        self.assertFalse(order.with_user(self.owner).iw_can_change_order_creator)
        with self.assertRaises(UserError):
            order.with_user(self.owner).action_iw_set_order_creator(self.creator.id)
        with self.assertRaises(UserError):
            self._handoff(second, self.owner, self.creator)
        second.action_post()
        first.button_draft()
        with self.assertRaises(UserError):
            order.with_user(self.creator).write({"iw_order_creator_id": self.creator.id})
        second.button_draft()
        order.with_user(self.creator).write({"iw_order_creator_id": self.creator.id})
        self.assertEqual(order.iw_order_creator_id, self.creator)
        first.action_post()
        self.assertTrue(first._iw_attribution_snapshot().lock_active)
        self.assertEqual(first._iw_attribution_snapshot().creator_id, self.creator)
        with self.assertRaises(UserError):
            order.write({"iw_order_creator_id": self.owner.id})
        self.assertEqual(order.create_uid, original_creator)

    def test_customer_owner_role_is_independent_of_creator(self):
        order, moves = self._make_order_and_two_invoices()
        first = moves[0]
        first.action_post()
        with self.assertRaises(AccessError):
            order.with_user(self.creator).write({"user_id": self.owner.id})
        with self.assertRaises(AccessError):
            self.customer.with_user(self.sales_manager).write({"user_id": self.creator.id})
        self.assertEqual(order.user_id, self.creator)
        order.with_user(self.customer_master).write({"user_id": self.owner.id})
        self.assertEqual(order.user_id, self.owner)
        self.assertEqual(first._iw_attribution_snapshot().owner_id, self.creator)
        self.customer.with_user(self.customer_master).write({"user_id": self.creator.id})
        self.assertEqual(self.customer.user_id, self.creator)
