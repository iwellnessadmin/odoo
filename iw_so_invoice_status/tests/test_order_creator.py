from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase, new_test_user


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
        copied = order.with_user(self.manager).copy()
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
            order.write({"iw_order_creator_id": self.peer.id, "client_order_ref": "Denied"})
        self.assertFalse(order.client_order_ref)
        with self.assertRaises(AccessError):
            order.with_user(self.peer).write({"iw_order_creator_id": self.peer.id})
        order.write({"iw_order_creator_id": self.sales_user.id, "client_order_ref": "Allowed"})
        self.assertEqual(order.client_order_ref, "Allowed")
        self.assertEqual(order.iw_order_creator_id, self.sales_user)

    def test_manager_correction_preserves_owner_and_tracks_actor(self):
        order = self._new_order(self.sales_user)
        order.with_user(self.manager).with_context(mail_notrack=True, tracking_disable=True).write({
            "iw_order_creator_id": self.peer.id,
        })
        self.assertEqual(order.iw_order_creator_id, self.peer)
        self.assertEqual(order.create_uid, self.sales_user)
        self.assertEqual(order.user_id, self.sales_user)
        self.assertEqual(order.write_uid, self.manager)
        self.env.cr.precommit.run()
        values = order.sudo().message_ids.tracking_value_ids.filtered(
            lambda value: value.field_id.name == "iw_order_creator_id"
        )
        self.assertTrue(any(
            value.old_value_integer == self.sales_user.id
            and value.new_value_integer == self.peer.id
            and value.mail_message_id.author_id == self.manager.partner_id
            for value in values
        ))

    def test_invalid_target_rejects_entire_batch(self):
        first = self._new_order(self.sales_user)
        second = self._new_order(self.peer)
        for invalid_user in (self.inactive, self.outside_user):
            with self.assertRaises(ValidationError):
                (first | second).with_user(self.manager).write({
                    "iw_order_creator_id": invalid_user.id,
                    "client_order_ref": "Denied",
                })
        self.assertEqual(first.iw_order_creator_id, self.sales_user)
        self.assertEqual(second.iw_order_creator_id, self.peer)
        self.assertFalse(first.client_order_ref or second.client_order_ref)
