from unittest.mock import patch

from odoo import Command, fields
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tests.common import new_test_user


@tagged("post_install", "-at_install", "iw_posted_delivery")
class TestPostedDelivery(AccountTestInvoicingCommon):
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
            "commitment_date": fields.Datetime.now(),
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
        self.assertEqual(invoice.iw_invoice_delivery_count, 0)
        with self.assertRaisesRegex(UserError, "No delivery orders are available"):
            invoice.action_iw_view_invoice_deliveries()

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
        self.assertEqual(invoice.iw_invoice_delivery_count, 1)
        delivery_action = invoice.action_iw_view_invoice_deliveries()
        self.assertEqual(delivery_action["res_model"], "stock.picking")
        self.assertEqual(delivery_action["res_id"], order.picking_ids.id)
        with self.assertRaisesRegex(UserError, "Dispatch is on hold"):
            order.picking_ids.button_validate()
        with self.assertRaisesRegex(UserError, "Dispatch is on hold"):
            order.picking_ids.move_ids._action_done()

    def test_pricelist_change_reprices_same_draft_and_locks_after_post(self):
        self.env["stock.quant"].sudo()._update_available_quantity(self.product, self.warehouse.lot_stock_id, 2)
        order = self._new_order()
        self._confirm_managed(order)
        invoice = order._create_invoices()
        price_list = self.env["product.pricelist"].sudo().create({
            "name": "Invoice-controlled repricing",
            "company_id": self.company.id,
            "currency_id": self.company.currency_id.id,
            "item_ids": [Command.create({"compute_price": "fixed", "fixed_price": 125})],
        })
        self.assertTrue(order.iw_can_amend_confirmed_pricelist)
        order.write({"pricelist_id": price_list.id})
        self.assertEqual(order.pricelist_id, price_list)
        self.assertEqual(order.order_line.price_unit, 125)
        self.assertEqual(order._create_invoices(), invoice)
        self.assertEqual(invoice.invoice_line_ids.price_unit, 125)
        self.assertEqual(invoice.iw_review_so_number, order.name)
        self.assertEqual(invoice.iw_review_pricelist, price_list.display_name)
        invoice.action_post()
        self.assertFalse(order.iw_can_amend_confirmed_pricelist)
        posted_pricelist = price_list.display_name
        self.assertEqual(invoice.sudo().iw_invoice_review_snapshot["pricelist"], posted_pricelist)
        price_list.sudo().name = "Renamed price list"
        invoice.invalidate_recordset(["iw_review_pricelist"])
        self.assertEqual(invoice.iw_review_pricelist, posted_pricelist)
        with self.assertRaises(UserError):
            order.write({"pricelist_id": False})

    def test_draft_review_uses_order_data_without_posting(self):
        order = self._new_order()
        shipping = self.partner_a.sudo().copy({
            "name": "Review recipient", "street": "Test shipping street",
            "parent_id": self.partner_a.id, "type": "delivery",
        })
        order.write({"partner_shipping_id": shipping.id})
        self._confirm_managed(order)
        invoice = order._create_invoices()
        self.assertEqual(invoice.iw_review_so_number, order.name)
        self.assertIn("Test shipping street", invoice.iw_review_shipping_address)
        self.assertEqual(invoice.iw_review_order_creator, order.iw_order_creator_id.name)
        self.assertIn("/report/html/iw_so_invoice_status.report_iw_invoice_review/", invoice.action_iw_preview_invoice_review()["url"])
        self.assertEqual(invoice.action_iw_print_invoice_review()["type"], "ir.actions.report")
        email_action = invoice.action_iw_prepare_draft_invoice_email()
        self.assertEqual(email_action["context"]["default_res_ids"], invoice.ids)
        html, _format = invoice.env["ir.actions.report"]._render_qweb_html(
            "iw_so_invoice_status.action_iw_invoice_review_pdf", invoice.ids,
        )
        self.assertIn(b"Draft Invoice", html)
        self.assertIn(b"Test shipping street", html)
        self.assertEqual(invoice.state, "draft")
        self.assertFalse(order.picking_ids)

    def test_registered_payment_releases_money_gate(self):
        self.env["stock.quant"].sudo()._update_available_quantity(self.product, self.warehouse.lot_stock_id, 2)
        order = self._new_order()
        # Supply the independent delivery scheduling prerequisite in the test fixture
        # before confirming. The original payment and dispatch assertions remain.
        delivery_values = {}
        if "x_studio_delivery_date" in order._fields:
            delivery_values["x_studio_delivery_date"] = fields.Date.today()
        if "x_studio_delivery_period" in order._fields:
            delivery_values["x_studio_delivery_period"] = "Anytime"
        if delivery_values:
            order.write(delivery_values)
        self._confirm_managed(order)
        invoice = order._create_invoices()
        invoice.action_post()
        self.assertFalse(invoice.sudo()._iw_dispatch_is_paid_or_approved(order))

        wizard = self.env["account.payment.register"].with_user(self.operator).with_company(self.company)
        wizard.with_context(active_model="account.move", active_ids=invoice.ids).create({
            "journal_id": self.company_data["default_journal_bank"].id,
            "payment_method_line_id": self.inbound_payment_method_line.id,
        }).action_create_payments()
        self.assertIn(invoice.payment_state, ("in_payment", "paid"))
        self.assertTrue(invoice.sudo()._iw_dispatch_is_paid_or_approved(order))
        order.picking_ids.button_validate()
        self.assertEqual(order.picking_ids.state, "done")

    def test_only_customer_approved_credit_releases_unpaid_invoice(self):
        self.env["stock.quant"].sudo()._update_available_quantity(self.product, self.warehouse.lot_stock_id, 2)
        order = self._new_order()
        term = self.env["account.payment.term"].sudo().create({
            "name": "Invoice-controlled 30 days",
            "company_id": self.company.id,
            "line_ids": [Command.create({"value": "percent", "value_amount": 100, "nb_days": 30})],
        })
        order.write({"payment_term_id": term.id})
        self._confirm_managed(order)
        invoice = order._create_invoices()
        invoice.action_post()
        self.assertEqual(invoice.payment_state, "not_paid")
        self.assertFalse(invoice.sudo()._iw_dispatch_is_paid_or_approved(order))
        order.partner_id.commercial_partner_id.sudo().with_company(self.company).property_payment_term_id = term
        self.assertTrue(invoice.sudo()._iw_dispatch_is_paid_or_approved(order))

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
