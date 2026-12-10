from odoo import api, fields, models
from odoo.addons.iw_so_invoice_status.posted_delivery import _ORDER_FLOW
from odoo.exceptions import UserError

from .loyalty import same_points
from .workflow import CouponOperation, coupon_operation, current_operation, lock_sale_orders


class SaleOrder(models.Model):
    _inherit = "sale.order"

    def _iw_managed_coupon_cards(self):
        orders = self.sudo()
        cards = orders.applied_coupon_ids | orders.order_line.coupon_id | orders.coupon_point_ids.coupon_id
        return cards.filtered(lambda card: card.program_id.iw_coupon_family_id)

    def _iw_coupon_source_snapshot(self):
        self.ensure_one()
        return {
            "company": self.company_id.id,
            "partner": self.partner_id.id,
            "invoice_partner": self.partner_invoice_id.id,
            "shipping_partner": self.partner_shipping_id.id,
            "currency": self.currency_id.id,
            "pricelist": self.pricelist_id.id,
            "fiscal_position": self.fiscal_position_id.id,
            "lines": [
                [
                    line.id, line.product_id.id, line.product_uom_id.id, line.product_uom_qty,
                    line.price_unit, line.discount, line.display_type or None, line.is_downpayment,
                    sorted(line.tax_ids.ids), line.reward_id.id, line.coupon_id.id, line.points_cost,
                ]
                for line in self.order_line.sorted("id")
            ],
            "coupon_ids": sorted(self.applied_coupon_ids.ids),
        }

    def _iw_coupon_source_review(self):
        self.ensure_one()
        raise UserError(self.env._("Review this managed Coupon order before continuing."))

    @api.model_create_multi
    def create(self, vals_list):
        with self.env.cr.savepoint():
            orders = super().create(vals_list)
            for order in orders.filtered(lambda item: item.state not in ("draft", "sent")):
                if order._iw_managed_coupon_cards():
                    order._iw_coupon_source_review()
        return orders

    def action_confirm(self):
        if not self._iw_managed_coupon_cards():
            return super().action_confirm()
        if len(self) != 1:
            raise UserError(self.env._("Confirm the managed Coupon order individually."))
        self.check_access("write")
        with self.env.cr.savepoint():
            store = lock_sale_orders(self.env, self)
            cards = self._iw_managed_coupon_cards()
            if len(cards) != 1 or self.state not in ("draft", "sent") or not self._iw_is_dispatch_channel():
                self._iw_coupon_source_review()
            store.lock_cards(cards.ids)
            cards.invalidate_recordset(flush=False)
            card = cards
            revision = card.program_id._iw_coupon_approved_revision()
            today = fields.Date.context_today(self.with_context(tz="Asia/Hong_Kong"))
            reward_lines = self.sudo().order_line.filtered(lambda line: line.coupon_id == card)
            used = sum(reward_lines.mapped("points_cost"))
            if (
                not revision or revision.company_id != self.company_id
                or not card.active or card.partner_id != self.partner_id
                or not card.expiration_date or card.expiration_date < today
                or not reward_lines or used <= 0 or not same_points(card.points, used)
            ):
                self._iw_coupon_source_review()

            self._iw_check_coupon_quote_output()
            reservations = self.env["iw.coupon.reservation"]
            if reservations.sudo().search_count([("card_id", "=", card.id), ("state", "=", "released")], limit=1):
                raise UserError(self.env._("Review the approved program revision before reusing this released Coupon."))
            if store.get_for_orders(self.ids, include_released=True):
                self._iw_coupon_source_review()
            claim = reservations._iw_reservation_update(
                "reserve", order_id=self.id, card_id=card.id, company_id=self.company_id.id,
                partner_id=self.partner_id.id, program_revision_id=revision.id, expiry_date=card.expiration_date,
            )
            snapshot = self.sudo()._iw_coupon_source_snapshot()
            operation = CouponOperation(self.env.cr, "confirm", self.id, card.id, used)
            with coupon_operation(operation):
                result = super().action_confirm()
            if (
                self.state != "sale" or len(operation.captured) != 1
                or not self.iw_posted_delivery_order or not same_points(card.points, used)
                or card.expiration_date != claim.expiry_date
                or self.sudo()._iw_coupon_source_snapshot() != snapshot
            ):
                self._iw_coupon_source_review()
            claim._iw_attach_confirmed(snapshot, operation.captured[0])
        return result

    def _action_cancel(self):
        self.check_access("write")
        with self.env.cr.savepoint():
            store = lock_sale_orders(self.env, self)
            rows = store.get_for_orders(self.ids)
            if not rows:
                if self.filtered(lambda order: order.state == "sale" and order._iw_managed_coupon_cards()):
                    raise UserError(self.env._("Review existing managed Coupon history before cancelling."))
                return super()._action_cancel()
            if len(self) != 1:
                raise UserError(self.env._("Cancel the managed Coupon order individually."))
            store.lock_cards([row.card_id for row in rows])
            row = store.get_for_orders(self.ids, lock=True)[0]
            if row.state != "reserved" or self.state != "sale":
                raise UserError(self.env._("Preserve the original Coupon evidence and use the approved workflow."))
            if self.sudo().invoice_ids or self.sudo().picking_ids:
                raise UserError(self.env._("Review the linked invoice and delivery before cancelling this Coupon order."))
            claim = self.env["iw.coupon.reservation"].sudo().browse(row.id)
            if not claim.deferred_history or not claim.protected_snapshot:
                self._iw_coupon_source_review()
            card = claim.card_id
            card.invalidate_recordset(["points", "expiration_date"], flush=False)
            points = card.points
            operation = CouponOperation(self.env.cr, "cancel", self.id, row.card_id, 0)
            with coupon_operation(operation):
                scoped = self.with_context(iw_order_flow=_ORDER_FLOW)
                result = super(SaleOrder, scoped)._action_cancel()
            if self.state != "cancel" or card.expiration_date != row.expiry_date or not same_points(card.points, points):
                self._iw_coupon_source_review()
            self.env["iw.coupon.reservation"]._iw_reservation_update("release", row.id)
        return result

    def write(self, vals):
        coupon_links = {"order_line", "applied_coupon_ids", "coupon_point_ids"}
        if "state" in vals or coupon_links.intersection(vals):
            self.check_access("write")
            store = lock_sale_orders(self.env, self)
            rows = store.get_for_orders(self.ids, include_released=True)
            guarded = self.filtered(lambda order: order._iw_managed_coupon_cards()) | self.browse(
                [row.order_id for row in rows],
            )
            active = current_operation(self.env.cr)
            for row in rows:
                if coupon_links.intersection(vals) and (
                    not active or active.order_id != row.order_id or active.phase not in ("confirm", "cancel")
                ):
                    self.browse(row.order_id)._iw_coupon_source_review()
            for order in guarded:
                next_state = vals.get("state", order.state)
                if next_state == order.state or {order.state, next_state} <= {"draft", "sent"}:
                    continue
                allowed = (
                    active and active.order_id == order.id and (
                        (active.phase == "confirm" and next_state == "sale")
                        or (active.phase == "cancel" and next_state == "cancel")
                    )
                )
                if not allowed:
                    raise UserError(self.env._("Use the managed Coupon confirmation or cancellation workflow."))
        return super().write(vals)
