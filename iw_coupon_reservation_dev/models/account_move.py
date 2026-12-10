from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.tools import SQL

from .loyalty import same_points
from .workflow import CouponOperation, coupon_operation, current_operation, lock_sale_orders


class AccountMove(models.Model):
    _inherit = "account.move"

    iw_coupon_origin_claim_id = fields.Many2one(
        "iw.coupon.reservation", readonly=True, copy=False, ondelete="restrict",
    )

    def _iw_coupon_guard_error(self):
        raise UserError(self.env._("Post the complete managed Coupon invoice through its original Sales order."))

    def _iw_coupon_order_axis(self):
        moves = self.sudo()
        candidates = moves.filtered(lambda move: move.move_type == "out_invoice")
        return (
            moves.iw_coupon_origin_claim_id.order_id
            | candidates.iw_managed_sale_order_id | candidates.invoice_line_ids.sale_line_ids.order_id
        )

    def _post(self, soft=True):
        orders = self._iw_coupon_order_axis()
        if not orders:
            return super()._post(soft=soft)
        self.check_access("write")
        with self.env.cr.savepoint():
            store = lock_sale_orders(self.env, orders)
            rows = store.get_for_orders(orders.ids, include_released=True)
            if not rows and not orders._iw_managed_coupon_cards():
                return super()._post(soft=soft)
            if len(self) != 1 or len(orders) != 1 or soft or not rows:
                self._iw_coupon_guard_error()
            active = [row for row in rows if row.state != "released"]
            if len(active) != 1:
                self._iw_coupon_guard_error()
            row = active[0]
            store.lock_cards([row.card_id])
            row = store.get_for_orders(orders.ids, lock=True)[0]
            order = orders
            self.env.cr.execute(SQL("SELECT id FROM account_move WHERE id = %s FOR UPDATE", self.id))
            self.invalidate_recordset(["state", "partner_id", "invoice_line_ids"], flush=False)
            card = self.env["loyalty.card"].sudo().browse(row.card_id)
            card.invalidate_recordset(flush=False)
            if row.state == "redeemed":
                audit = self.env["loyalty.history"].sudo().browse(row.history_id).exists()
                if (
                    self.state == "posted" and row.invoice_id == self.id and audit
                    and audit.card_id == card and audit.order_model == "sale.order"
                    and audit.order_id == order.id and not audit.issued
                    and audit.used > 0 and same_points(card.points, 0) and card.expiration_date == row.expiry_date
                ):
                    return self
                self._iw_coupon_guard_error()
            self._iw_coupon_validate_reserved(order, card, row)
            claim = self.env["iw.coupon.reservation"].sudo().browse(row.id)
            history = claim.deferred_history
            points = card.points
            self._iw_coupon_check_no_native_debit(order, card)
            operation = CouponOperation(
                self.env.cr, "post", order.id, card.id, history["used"], history_values=history,
                remaining_points=points - history["used"],
            )
            accounting = CouponOperation(self.env.cr, "account_post", order.id, card.id, 0, invoice_id=self.id)
            with coupon_operation(accounting):
                posted = super()._post(soft=soft)
            if (
                self not in posted or self.state != "posted" or not order.iw_posted_delivery_order
                or not order.locked or len(order.picking_ids) != 1
                or order.picking_ids.state != "assigned"
                or order.picking_ids.location_dest_id.usage != "customer"
                or not same_points(card.points, points)
            ):
                self._iw_coupon_guard_error()
            self._iw_coupon_check_no_native_debit(order, card)
            with coupon_operation(operation):
                debit = self.env["loyalty.history"].sudo().with_context(
                    default_card_id=False, default_linked_loyalty_history_id=False,
                ).create(history)
            card.invalidate_recordset(["points", "expiration_date"], flush=False)
            if (
                len(debit) != 1 or debit.card_id != card or not same_points(debit.used, operation.used)
                or not same_points(card.points, operation.remaining_points) or card.expiration_date != row.expiry_date
            ):
                self._iw_coupon_guard_error()
            self.env["iw.coupon.reservation"]._iw_reservation_update(
                "redeem", row.id, invoice_id=self.id, history_id=debit.id,
            )
        return posted

    def _iw_coupon_validate_reserved(self, order, card, row):
        claim = self.env["iw.coupon.reservation"].sudo().browse(row.id)
        source, complete = self.sudo()._iw_source_orders()
        revision = card.program_id._iw_coupon_approved_revision()
        today = fields.Date.context_today(self.with_context(tz="Asia/Hong_Kong"))
        history = claim.deferred_history or {}
        if (
            self.state != "draft" or self.move_type != "out_invoice"
            or order.state != "sale" or not complete or source != order or self.iw_managed_sale_order_id != order
            or self.sudo().iw_coupon_origin_claim_id.id != row.id
            or self.company_id.id != row.company_id or order.company_id.id != row.company_id
            or order.partner_id.id != row.partner_id or self.partner_id != order.partner_invoice_id
            or order._iw_managed_coupon_cards() != card or card.partner_id != order.partner_id
            or not card.active or card.expiration_date != row.expiry_date or row.expiry_date < today
            or not revision or revision.id != row.program_revision_id
            or not claim.protected_snapshot or claim.protected_snapshot != order._iw_coupon_source_snapshot()
            or history.get("card_id") != card.id or history.get("order_model") != "sale.order"
            or history.get("order_id") != order.id or history.get("issued") or not history.get("used", 0) > 0
            or not same_points(card.points, history["used"])
        ):
            self._iw_coupon_guard_error()

    def _iw_coupon_check_no_native_debit(self, order, card):
        existing = self.env["loyalty.history"].sudo().search_count([
            ("order_model", "=", "sale.order"), ("order_id", "=", order.id), ("card_id", "=", card.id),
        ], limit=1)
        if existing:
            self._iw_coupon_guard_error()

    def _iw_check_redeemed_coupon_moves(self):
        if self.env["iw.coupon.reservation"].sudo().search_count([
            ("invoice_id", "in", self.ids), ("state", "=", "redeemed"),
        ], limit=1):
            raise UserError(self.env._("Preserve the posted Coupon audit trail and use the approved refund workflow."))

    def button_cancel(self):
        self._iw_check_redeemed_coupon_moves()
        return super().button_cancel()

    def button_draft(self):
        self._iw_check_redeemed_coupon_moves()
        return super().button_draft()

    def _iw_require_native_coupon_post(self):
        orders = self._iw_coupon_order_axis()
        if not orders:
            return
        active = current_operation(self.env.cr)
        if active and active.phase == "account_post" and self.ids == [active.invoice_id]:
            return
        store = lock_sale_orders(self.env, orders)
        if self.sudo().iw_coupon_origin_claim_id or orders._iw_managed_coupon_cards() or store.get_for_orders(
            orders.ids, include_released=True,
        ):
            self._iw_coupon_guard_error()

    def _iw_bind_coupon_invoice_origins(self):
        for move in self.filtered(lambda invoice: invoice.state == "draft" and invoice.move_type == "out_invoice"):
            orders = move._iw_coupon_order_axis()
            if not orders:
                continue
            store = lock_sale_orders(self.env, orders)
            rows = store.get_for_orders(orders.ids)
            if not rows:
                if orders._iw_managed_coupon_cards():
                    self._iw_coupon_guard_error()
                continue
            if len(rows) != 1 or len(orders) != 1 or rows[0].state != "reserved":
                self._iw_coupon_guard_error()
            previous = move.sudo().iw_coupon_origin_claim_id.id
            if previous and previous != rows[0].id:
                self._iw_coupon_guard_error()
            if not previous:
                super(AccountMove, move.sudo()).write({"iw_coupon_origin_claim_id": rows[0].id})

    @api.model_create_multi
    def create(self, vals_list):
        if any("iw_coupon_origin_claim_id" in vals for vals in vals_list):
            self._iw_coupon_guard_error()
        with self.env.cr.savepoint():
            moves = super(AccountMove, self.with_context(default_iw_coupon_origin_claim_id=False)).create(vals_list)
            moves.filtered(lambda move: move.state == "posted")._iw_require_native_coupon_post()
            moves._iw_bind_coupon_invoice_origins()
        return moves

    def write(self, vals):
        if "iw_coupon_origin_claim_id" in vals:
            self._iw_coupon_guard_error()
        if {"move_type", "company_id", "partner_id", "iw_managed_sale_order_id"}.intersection(vals):
            for move in self.sudo().filtered("iw_coupon_origin_claim_id"):
                order = move.iw_coupon_origin_claim_id.order_id
                fixed = {
                    "move_type": "out_invoice", "company_id": order.company_id.id,
                    "partner_id": order.partner_invoice_id.id, "iw_managed_sale_order_id": order.id,
                }
                if any(val != fixed[field] for field, val in vals.items() if field in fixed):
                    self._iw_coupon_guard_error()
        if "state" in vals and vals["state"] in ("draft", "cancel"):
            self._iw_check_redeemed_coupon_moves()
        if vals.get("state") == "posted":
            self._iw_require_native_coupon_post()
        return super().write(vals)

    def unlink(self):
        self._iw_check_redeemed_coupon_moves()
        return super().unlink()
