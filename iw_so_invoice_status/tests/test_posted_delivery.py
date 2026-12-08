from unittest.mock import patch

from odoo import Command
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tests.common import new_test_user


@tagged("post_install", "-at_install", "iw_posted_delivery")
class TestPostedDelivery(AccountTestInvoicingCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.company_data["company"]
        cls.operator = new_test_user(
            cls.env, login="iw_posted_delivery_operator",
            groups="sales_team.group_sale_manager,account.group_account_manager,stock.group_stock_manager",
            company_id=cls.company.id, company_ids=[Command.set(cls.company.ids)],
        )
        cls.warehouse = cls.env["stock.warehouse"].search([("company_id", "=", cls.company.id)], limit=1)
        cls.product = cls.env["product.product"].create({
            "name": "Invoice-controlled delivery test product",
            "type": "consu",
            "is_storable": True,
            "invoice_policy": "order",
            "list_price": 100,
            "property_account_income_id": cls.company_data["default_account_revenue"].id,
        })

    def _new_order(self):
        return self.env["sale.order"].with_user(self.operator).with_company(self.company).create({
            "partner_id": self.partner_a.id,
            "warehouse_id": self.warehouse.id,
            "order_line": [Command.create({
                "product_id": self.product.id,
                "product_uom_qty": 1,
                "price_unit": 100,
            })],
        })

    def _confirm_managed(self, order):
        with patch.object(type(order), "_iw_is_dispatch_channel", return_value=True):
            order.action_confirm()
        self.assertTrue(order.iw_posted_delivery_order)
        self.assertFalse(order.picking_ids)

    def test_save_updates_same_draft_then_post_creates_delivery(self):
        self.env["stock.quant"].sudo()._update_available_quantity(self.product, self.warehouse.lot_stock_id, 4)
        order = self._new_order()
        self._confirm_managed(order)
        invoice = order._create_invoices()
        line = invoice.invoice_line_ids
        self.assertEqual(invoice.state, "draft")
        self.assertFalse(order.picking_ids)

        order.write({"order_line": [Command.update(order.order_line.id, {
            "product_uom_qty": 3,
            "price_unit": 80,
        })]})
        self.assertEqual(order._create_invoices(), invoice)
        self.assertEqual(invoice.invoice_line_ids, line)
        self.assertEqual(line.quantity, 3)
        self.assertEqual(line.price_unit, 80)
        with self.assertRaises(UserError):
            line.write({"price_unit": 1})
        self.assertFalse(order.picking_ids)

        invoice.action_post()
        self.assertEqual(invoice.state, "posted")
        self.assertTrue(order.locked)
        self.assertEqual(order.picking_ids.state, "assigned")
        self.assertEqual(order.picking_ids.move_ids.product_uom_qty, 3)
        with self.assertRaisesRegex(UserError, "Dispatch is on hold"):
            order.picking_ids.move_ids._action_done()

    def test_shortage_leaves_invoice_draft_without_transfer(self):
        order = self._new_order()
        self._confirm_managed(order)
        invoice = order._create_invoices()
        with self.assertRaisesRegex(UserError, "not enough available stock"):
            invoice.action_post()
        self.assertEqual(invoice.state, "draft")
        self.assertFalse(order.picking_ids)
        self.assertFalse(order.locked)

    def test_other_orders_keep_normal_stock_timing(self):
        order = self._new_order()
        order.action_confirm()
        self.assertFalse(order.iw_posted_delivery_order)
        self.assertTrue(order.picking_ids)
