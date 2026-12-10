from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from .reservation_store import ReservationConflict, ReservationStore, install_indexes


class CouponReservation(models.Model):
    _name = "iw.coupon.reservation"
    _description = "Durable Coupon Reservation"
    _check_company_auto = True

    order_id = fields.Many2one("sale.order", required=True, ondelete="restrict", index=True, check_company=True)
    card_id = fields.Many2one("loyalty.card", required=True, ondelete="restrict", index=True)
    company_id = fields.Many2one("res.company", required=True, ondelete="restrict", index=True)
    partner_id = fields.Many2one("res.partner", required=True, ondelete="restrict")
    program_revision_id = fields.Many2one(
        "iw.coupon.program.revision", required=True, ondelete="restrict", check_company=True,
    )
    expiry_date = fields.Date(required=True)
    state = fields.Selection(
        [("reserved", "Reserved"), ("redeemed", "Redeemed"), ("released", "Released")],
        required=True, index=True,
    )
    invoice_id = fields.Many2one("account.move", ondelete="restrict", check_company=True)
    history_id = fields.Many2one("loyalty.history", ondelete="restrict")
    protected_snapshot = fields.Json(readonly=True)
    deferred_history = fields.Json(readonly=True)

    _state_evidence = models.Constraint(
        "CHECK ((state IN ('reserved', 'released') AND invoice_id IS NULL AND history_id IS NULL) "
        "OR (state = 'redeemed' AND invoice_id IS NOT NULL AND history_id IS NOT NULL))",
        "A redeemed Coupon requires both its posted invoice and original history evidence.",
    )

    def init(self):
        super().init()
        install_indexes(self.env.cr)

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError(self.env._("Coupon reservations are created by verified Sales transactions."))

    def write(self, vals):
        raise AccessError(self.env._("Coupon reservations are changed only by verified transactions."))

    def unlink(self):
        raise AccessError(self.env._("Preserve the Coupon reservation audit trail."))

    def _iw_attach_confirmed(self, snapshot, history):
        self.ensure_one()
        if self.state != "reserved" or self.protected_snapshot or self.deferred_history:
            raise UserError(self.env._("The Coupon reservation captured another confirmation."))
        super(CouponReservation, self).write({"protected_snapshot": snapshot, "deferred_history": history})

    @api.model
    def _iw_reservation_update(self, method, *args, **kwargs):
        kwargs["actor_id"] = self.env.uid
        try:
            row = getattr(ReservationStore(self.env.cr), method)(*args, **kwargs)
        except ReservationConflict as error:
            raise UserError(self.env._("The Coupon reservation conflicts with another transaction.")) from error
        record = self.sudo().browse(row.id)
        record.invalidate_recordset(flush=False)
        return record
