from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime

from odoo import api, fields, models
from odoo.exceptions import AccessError
from odoo.tools import float_compare

from .workflow import current_operation


@dataclass
class CouponIssuance:
    cursor: object
    program_id: int
    partner_id: int
    expiration_date: date
    points: float
    granted_card_id: int | None = None


_coupon_issuance = ContextVar("iw_coupon_issuance", default=None)


def same_points(first, second):
    return float_compare(first, second, precision_digits=6) == 0


def history_payload(values):
    return {
        name: fields.Datetime.to_string(value) if isinstance(value, datetime)
        else fields.Date.to_string(value) if isinstance(value, date) else value
        for name, value in values.items()
    }


class LoyaltyCard(models.Model):
    _inherit = "loyalty.card"

    @api.model_create_multi
    def create(self, vals_list):
        defaults = self.default_get([
            "program_id", "points", "expiration_date", "partner_id", "history_ids", "company_id", "order_id",
        ])
        issuance = None
        for vals in vals_list:
            spec = defaults | vals
            program = self.env["loyalty.program"].browse(spec.get("program_id"))
            if not program.sudo().iw_coupon_family_id:
                continue
            if len(vals_list) != 1:
                raise AccessError(self.env._("Issue each managed Coupon through its individual controlled workflow."))
            if not self.env.user.has_group("iw_coupon_reservation_dev.group_coupon_marketing"):
                raise AccessError(self.env._("Managed Coupon issuance requires an approved Marketing role."))
            program.check_access("read")
            customer = self.env["res.partner"].browse(spec.get("partner_id")).exists()
            customer.check_access("read")
            if (
                not customer or program.company_id not in self.env.companies
                or (customer.company_id and customer.company_id != program.company_id)
                or spec.get("history_ids") or spec.get("order_id")
                or (spec.get("company_id") and spec["company_id"] != program.company_id.id)
            ):
                raise AccessError(self.env._("Issue managed Coupons only to eligible customers in the approved company."))
            program._iw_coupon_require_issuance()
            today = fields.Date.context_today(self.with_context(tz="Asia/Hong_Kong"))
            expiry = fields.Date.to_date(spec.get("expiration_date"))
            required = program.reward_ids.required_points
            if not spec.get("partner_id") or not expiry or expiry < today or not same_points(
                spec.get("points") or 0, required,
            ):
                raise AccessError(self.env._("The approved single-use Coupon requires a customer, expiry, and exact balance."))
            issuance = CouponIssuance(self.env.cr, program.id, customer.id, expiry, required)
        if issuance:
            with self.env.cr.savepoint():
                token = _coupon_issuance.set(issuance)
                try:
                    card = super(LoyaltyCard, self.with_context(loyalty_no_mail=True)).create(vals_list)
                finally:
                    _coupon_issuance.reset(token)
                if issuance.granted_card_id != card.id or not same_points(card.points, issuance.points):
                    raise AccessError(self.env._("The managed Coupon did not record its exact approved initial balance."))
                return card
        return super().create(vals_list)

    def write(self, vals):
        protected = {
            "points", "expiration_date", "program_id", "active", "partner_id", "code",
            "order_id", "history_ids", "company_id",
        }
        if protected.intersection(vals):
            cards = self.sudo().filtered(lambda card: card.program_id.iw_coupon_family_id)
            new_program = self.env["loyalty.program"].sudo().browse(vals.get("program_id"))
            if new_program.iw_coupon_family_id or cards:
                active = current_operation(self.env.cr)
                allowed = (
                    active and active.phase == "post" and self.ids == [active.card_id]
                    and set(vals) == {"points"} and active.remaining_points is not None
                    and same_points(vals["points"], active.remaining_points)
                )
                if not allowed:
                    raise AccessError(self.env._("Use the approved workflow to change a managed Coupon."))
        return super().write(vals)

    def unlink(self):
        if self.sudo().program_id.iw_coupon_family_id:
            raise AccessError(self.env._("Preserve the managed Coupon record and its balance history."))
        return super().unlink()


class LoyaltyHistory(models.Model):
    _inherit = "loyalty.history"

    @api.model_create_multi
    def create(self, vals_list):
        defaults = self.default_get(["card_id", "linked_loyalty_history_id"])
        entries = []
        active = current_operation(self.env.cr)
        issuance = _coupon_issuance.get()
        for vals in vals_list:
            values = defaults | vals
            card = self.env["loyalty.card"].sudo().browse(values.get("card_id"))
            linked = self.sudo().browse(values.get("linked_loyalty_history_id"))
            if not card.program_id.iw_coupon_family_id and not linked.card_id.program_id.iw_coupon_family_id:
                entries.append(vals)
                continue
            if (
                issuance and issuance.cursor is self.env.cr and issuance.granted_card_id is None
                and card.program_id.id == issuance.program_id and card.partner_id.id == issuance.partner_id
                and card.expiration_date == issuance.expiration_date and not linked
                and same_points(values.get("issued", 0), issuance.points) and not values.get("used")
                and not values.get("order_id")
            ):
                issuance.granted_card_id = card.id
                entries.append(vals)
                continue
            permitted = (
                active and active.card_id == card.id and values.get("order_model") == "sale.order"
                and values.get("order_id") == active.order_id and not values.get("issued")
                and same_points(values.get("used", 0), active.used)
                and (not linked or linked.card_id == card)
            )
            if permitted and active.phase == "confirm" and not active.captured:
                active.captured.append(history_payload(vals))
                continue
            if permitted and active.phase == "post" and history_payload(vals) == active.history_values:
                entries.append(vals)
                continue
            raise AccessError(self.env._("Managed Coupon history accepts only a verified lifecycle event."))
        return super().create(entries) if entries else self.browse()

    def write(self, vals):
        new_card = self.env["loyalty.card"].sudo().browse(vals.get("card_id"))
        new_link = self.sudo().browse(vals.get("linked_loyalty_history_id"))
        old = self.sudo()
        cards = old.card_id | old.linked_loyalty_history_id.card_id | new_card | new_link.card_id
        if cards.program_id.iw_coupon_family_id:
            raise AccessError(self.env._("Preserve the original managed Coupon history."))
        return super().write(vals)

    def unlink(self):
        old = self.sudo()
        if (old.card_id | old.linked_loyalty_history_id.card_id).program_id.iw_coupon_family_id:
            raise AccessError(self.env._("Preserve the original managed Coupon history."))
        return super().unlink()
