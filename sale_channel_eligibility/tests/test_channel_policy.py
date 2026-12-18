from odoo import Command
from odoo.exceptions import ValidationError, AccessError
from odoo.tests import TransactionCase, tagged
from odoo.fields import Domain


@tagged("post_install", "-at_install")
class TestSaleChannelPolicy(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.enable_sale_channel_policy = True
        cls.channels = cls.env["sale.channel.policy"].create([
            {"name": "Fixture M", "code": "FIXTURE_M"},
            {"name": "Fixture D", "code": "FIXTURE_D"},
            {"name": "Fixture E", "code": "FIXTURE_E"},
        ])
        cls.m, cls.d, cls.e = cls.channels
        cls.customer = cls.env["res.partner"].create({"name": "Channel fixture customer"})
        cls.products = cls.env["product.template"].create([
            {"name": "Fixture A", "allowed_sale_channel_ids": [Command.set(cls.m.ids)]},
            {"name": "Fixture B", "allowed_sale_channel_ids": [Command.set((cls.d | cls.e).ids)]},
            {"name": "Fixture C", "allowed_sale_channel_ids": [Command.set(cls.channels.ids)]},
            {"name": "Fixture D"},
            {"name": "Fixture E", "sale_ok": False, "allowed_sale_channel_ids": [Command.set(cls.m.ids)]},
        ])
        cls.a, cls.b, cls.c, cls.none, cls.notsale = cls.products
        cls.sale = cls.env["sale.order"]
        cls.line = cls.env["sale.order.line"]

    def order(self, channel=None):
        return self.sale.create({
            "partner_id": self.customer.id,
            "eligibility_channel_id": channel.id if channel else False,
        })

    def add(self, order, template):
        return self.line.create({
            "order_id": order.id,
            "product_id": template.product_variant_id.id,
            "product_uom_qty": 1,
        })

    def test_catalog_intersection(self):
        for channel, expected in [(self.m, self.a | self.c), (self.d, self.b | self.c), (self.e, self.b | self.c), (None, self.products.browse())]:
            order = self.order(channel)
            actual = self.env["product.product"].search(
                order._get_product_catalog_domain() & Domain("product_tmpl_id", "in", self.products.ids)
            ).product_tmpl_id
            self.assertEqual(actual, expected)

    def test_forbidden_create_atomic(self):
        order = self.order(self.m)
        for template in (self.b, self.none, self.notsale):
            with self.assertRaises(ValidationError):
                self.add(order, template)
        self.assertFalse(order.order_line)
        self.assertEqual(self.add(order, self.a).product_id, self.a.product_variant_id)

    def test_missing_channel(self):
        order = self.order()
        with self.assertRaises(ValidationError):
            self.add(order, self.a)

    def test_switch_conflict_atomic(self):
        order = self.order(self.m)
        line = self.add(order, self.a)
        with self.assertRaises(ValidationError):
            order.write({"eligibility_channel_id": self.d.id})
        self.assertEqual(order.eligibility_channel_id, self.m)
        self.assertEqual(order.order_line, line)

    def test_switch_shared(self):
        order = self.order(self.m)
        self.add(order, self.c)
        order.write({"eligibility_channel_id": self.d.id})
        self.assertEqual(order.eligibility_channel_id, self.d)

    def test_invalid_line_write(self):
        order = self.order(self.m)
        line = self.add(order, self.a)
        with self.assertRaises(ValidationError):
            line.write({"product_id": self.b.product_variant_id.id})
        self.assertEqual(line.product_id, self.a.product_variant_id)

    def test_confirm_after_master_change(self):
        order = self.order(self.m)
        self.add(order, self.a)
        self.a.allowed_sale_channel_ids = [Command.clear()]
        with self.assertRaises(ValidationError):
            order.action_confirm()
        self.assertEqual(order.state, "draft")

    def test_archive_channel(self):
        order = self.order(self.m)
        self.m.active = False
        with self.assertRaises(ValidationError):
            self.add(order, self.a)

    def test_section(self):
        order = self.order()
        self.line.create({"order_id": order.id, "display_type": "line_section", "name": "Section fixture"})
        self.assertEqual(len(order.order_line), 1)

    def test_copy_with_invalid_channel(self):
        order = self.order(self.m)
        self.add(order, self.a)
        with self.assertRaises(ValidationError):
            order.copy({"eligibility_channel_id": self.d.id})

    def test_policy_disabled_native(self):
        self.env.company.enable_sale_channel_policy = False
        order = self.order()
        self.assertEqual(self.add(order, self.b).product_id, self.b.product_variant_id)

    def test_direct_state_transition_invalid(self):
        order = self.order(self.m)
        self.add(order, self.a)
        self.a.allowed_sale_channel_ids = [Command.clear()]
        with self.assertRaises(ValidationError):
            order.write({"state": "sale"})
        self.assertEqual(order.state, "draft")

    def test_quantity_edit_after_revocation(self):
        order = self.order(self.m)
        line = self.add(order, self.a)
        self.a.allowed_sale_channel_ids = [Command.clear()]
        with self.assertRaises(ValidationError):
            line.write({"product_uom_qty": 2})
        self.assertEqual(line.product_uom_qty, 1)

    def test_stable_channel_code(self):
        with self.assertRaises(ValidationError):
            self.m.code = "REPLACEMENT"
        self.assertEqual(self.m.code, "FIXTURE_M")

    def test_seller_cannot_change_policy(self):
        from odoo.tests.common import new_test_user
        seller = new_test_user(
            self.env, login="fixture_channel_seller",
            groups="sales_team.group_sale_salesman",
        )
        self.assertEqual(self.m.with_user(seller).name, self.m.name)
        with self.assertRaises(AccessError):
            self.m.with_user(seller).write({"name": "Unauthorized"})
        with self.assertRaises(AccessError):
            self.a.with_user(seller).write({"allowed_sale_channel_ids": [Command.link(self.d.id)]})
        with self.assertRaises(AccessError):
            self.a.product_variant_id.with_user(seller).write({"allowed_sale_channel_ids": [Command.link(self.d.id)]})
        with self.assertRaises(AccessError):
            self.env.company.with_user(seller).write({"enable_sale_channel_policy": False})
        self.assertEqual(self.a.allowed_sale_channel_ids, self.m)
