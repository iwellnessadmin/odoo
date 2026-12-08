from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase, new_test_user
from odoo.tools import html2plaintext


@tagged("post_install", "-at_install")
class TestOrderCreator(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sales_user = new_test_user(cls.env, login="iw_oc_sales", groups="sales_team.group_sale_salesman")
        cls.peer = new_test_user(cls.env, login="iw_oc_peer", groups="sales_team.group_sale_salesman")
        cls.manager = new_test_user(cls.env, login="iw_oc_manager", groups="sales_team.group_sale_manager")
        cls.inactive = new_test_user(cls.env, login="iw_oc_inactive", groups="base.group_user")
        cls.inactive.active = False
        outside_company = cls.env["res.company"].create({"name": "Order Creator other company"})
        cls.outside_user = new_test_user(
            cls.env, login="iw_oc_outside", groups="base.group_user",
            company_id=outside_company.id, company_ids=[Command.set(outside_company.ids)],
        )
        cls.customer = cls.env["res.partner"].create({"name": "Order Creator regression customer"})
        cls.orders = cls.env["sale.order"]

    def _new_order(self, actor):
        return self.orders.with_user(actor).create({
            "partner_id": self.customer.id,
            "user_id": actor.id,
        })

    def test_creation_and_copy_use_actual_actor(self):
        order = self._new_order(self.sales_user)
        self.assertEqual(order.iw_order_creator_id, self.sales_user)
        self.assertEqual(order.create_uid, self.sales_user)
        copied = order.with_user(self.manager).copy({"user_id": self.manager.id})
        self.assertEqual(copied.iw_order_creator_id, self.manager)
        self.assertEqual(copied.create_uid, self.manager)
        values = {"partner_id": self.customer.id, "user_id": self.sales_user.id}
        with self.assertRaises(AccessError):
            self.orders.with_user(self.sales_user).create(dict(values, iw_order_creator_id=self.peer.id))
        with self.assertRaises(AccessError):
            self.orders.with_user(self.sales_user).with_context(default_iw_order_creator_id=self.peer.id).create(values)

    def test_sales_can_keep_creator_and_edit_regular_fields(self):
        order = self._new_order(self.sales_user)
        with self.assertRaises(AccessError):
            order.with_user(self.peer).write({"iw_order_creator_id": self.peer.id})
        order.write({"iw_order_creator_id": self.peer.id, "client_order_ref": "Allowed"})
        self.assertEqual(order.client_order_ref, "Allowed")
        self.assertEqual(order.iw_order_creator_id, self.peer)
        order.write({"iw_order_creator_id": self.sales_user.id})
        self.assertEqual(order.iw_order_creator_id, self.sales_user)

    def test_manager_correction_preserves_owner_and_tracks_actor(self):
        order = self._new_order(self.sales_user)
        self.env.cr.precommit.run()
        previous_messages = order.sudo().message_ids
        order.with_user(self.manager).with_context(mail_notrack=True, tracking_disable=True).write({
            "iw_order_creator_id": self.peer.id,
        })
        self.assertEqual(order.iw_order_creator_id, self.peer)
        self.assertEqual(order.create_uid, self.sales_user)
        self.assertEqual(order.user_id, self.sales_user)
        self.assertEqual(order.write_uid, self.manager)
        self.env.cr.precommit.run()
        messages = (order.sudo().message_ids - previous_messages).filtered(
            lambda message: message.message_type == "tracking" and message.author_id == self.manager.partner_id
        )
        expected = ("Order Creator", self.sales_user.name, self.peer.name)
        self.assertTrue(any(all(value in html2plaintext(message.body) for value in expected) for message in messages))

    def test_invalid_target_rejects_entire_batch(self):
        first = self._new_order(self.sales_user)
        second = self._new_order(self.peer)
        for invalid_user in (self.inactive, self.outside_user):
            with self.assertRaises(AccessError):
                (first | second).with_user(self.manager).write({
                    "iw_order_creator_id": invalid_user.id,
                    "client_order_ref": "Denied",
                })
        self.assertEqual(first.iw_order_creator_id, self.sales_user)
        self.assertEqual(second.iw_order_creator_id, self.peer)
        self.assertFalse(first.client_order_ref or second.client_order_ref)
