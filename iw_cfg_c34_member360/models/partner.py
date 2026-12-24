import logging
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from dateutil.relativedelta import relativedelta
from odoo import api, models, _, SUPERUSER_ID
from odoo.exceptions import AccessError, UserError

_logger = logging.getLogger(__name__)
_GROUP = "iw_cfg_c34_member360.group_member360_service"
# identity token is deliberately not a serializable context flag. Only the
# private calculation path below has this object.
_TOKEN = object()
_METRICS = {
    "x_studio_first_purchase_date": "date",
    "x_studio_last_purchase_date": "date",
    "x_studio_12m_sales_amount": "monetary",
    "x_studio_12m_sales_count": "integer",
    "x_studio_total_sales_amount": "monetary",
    "x_studio_total_sales_count": "integer",
}
_AMOUNTS = {k for k, v in _METRICS.items() if v == "monetary"}
_DATES = {k for k, v in _METRICS.items() if v == "date"}
_COMPANY_NAME = "I Wellness (HK) Co., Ltd."
_HK = ZoneInfo("Asia/Hong_Kong")

def next_02_hkt(now_utc=None):
    now = (now_utc or datetime.now(timezone.utc)).astimezone(_HK)
    nxt = datetime.combine(now.date(), time(2), tzinfo=_HK)
    if nxt <= now:
        nxt += timedelta(days=1)
    return nxt.astimezone(timezone.utc).replace(tzinfo=None)

class ResPartner(models.Model):
    _inherit = "res.partner"

    @api.model
    def _iw_member_service(self):
        return self.env.uid != SUPERUSER_ID and self.env.user.has_group(_GROUP)

    @api.model
    def _iw_member_token_ok(self):
        return self._iw_member_service() and self.env.context.get("_iw_member_calculation_token") is _TOKEN

    def _iw_member_guard(self, vals_list, check_context=False):
        protected = set(_METRICS)
        has_metrics = any(protected.intersection(vals) for vals in vals_list)
        has_defaults = check_context and any("default_" + k in self.env.context for k in protected)
        if (has_metrics or has_defaults) and not self._iw_member_token_ok():
            raise AccessError(_("Purchase Info values can only be changed by the approved calculation service."))
        if self._iw_member_service() and (
            not self._iw_member_token_ok() or any(set(vals) - protected for vals in vals_list)
        ):
            raise AccessError(_("The calculation service cannot directly edit contact records."))

    @api.model_create_multi
    def create(self, vals_list):
        self._iw_member_guard(vals_list, check_context=True)
        if self._iw_member_service():
            raise AccessError(_("The calculation service cannot create contacts."))
        # Do not create or redeclare Studio fields. On a clean build their
        # exact source schema must be replayed before calculation.
        zeros = {k: False if typ == "date" else 0 for k, typ in _METRICS.items() if k in self._fields}
        vals_list = [dict(vals, **zeros) for vals in vals_list]
        return super().create(vals_list)

    def write(self, vals):
        self._iw_member_guard([vals])
        return super().write(vals)

    def unlink(self):
        if self._iw_member_service():
            raise AccessError(_("The calculation service cannot delete contacts."))
        return super().unlink()

    def copy_data(self, default=None):
        self._iw_member_guard([default or {}], check_context=True)
        out = super().copy_data(default)
        for vals in out:
            for k in _METRICS:
                vals.pop(k, None)
        return out

    @api.model
    def _iw_member_next_02_hkt(self):
        return next_02_hkt()

    @api.model
    def _iw_member360_recalculate(self, dry_run=False):
        """Private server-action target. No arbitrary record/field input."""
        user = self.env.user
        if not self._iw_member_service() or user.has_group("base.group_system") or user.has_group("account.group_account_manager"):
            raise AccessError(_("Only the dedicated non-administrator Member 360 calculation service may run this action."))
        company = self.env.company
        if user.company_ids != company or user.company_id != company:
            raise AccessError(_("The Member 360 service must be assigned to exactly the approved company."))
        if company.name != _COMPANY_NAME or company.currency_id.name != "HKD" or company.account_fiscal_country_id.code != "HK":
            raise UserError(_("Member 360 STOP: the approved Hong Kong company and HKD are required."))
        scoped = self.with_context(allowed_company_ids=[company.id], lang="en_US", active_test=False, tracking_disable=True, mail_notrack=True, mail_create_nosubscribe=True)
        P = scoped.sudo()
        if "x_contact_group" not in P.env or "x_studio_contact_group" not in P._fields:
            raise UserError(_("Member 360 STOP: Contact Group schema is missing."))
        if P._fields["x_studio_contact_group"].type not in ("many2one", "many2many") or P._fields["x_studio_contact_group"].comodel_name != "x_contact_group":
            raise UserError(_("Member 360 STOP: Contact Group field type is invalid."))
        for field, typ in _METRICS.items():
            if field not in P._fields or P._fields[field].type != typ or not P._fields[field].store:
                raise UserError(_("Member 360 STOP: the six stored Purchase Info fields are not ready."))
        groups = P.env["x_contact_group"].search([("x_name", "=", "Customer")], limit=2)
        if len(groups) != 1 or ("x_active" in groups._fields and not groups.x_active):
            raise UserError(_("Member 360 STOP: Customer Contact Group missing, inactive, or ambiguous."))
        customers = P.search([("active","=",True), ("company_id", "in", [False, company.id]), ("x_studio_contact_group", "in", groups.ids)])
        # The latest approved contact-group policy is exclusive. Fail closed on
        # legacy dual-group contacts rather than calculate on a disputed scope.
        if any(len(p.x_studio_contact_group) != 1 for p in customers):
            raise UserError(_("Member 360 STOP: ambiguous Customer Contact Group membership."))
        customer_ids = set(customers.ids)
        Move = P.env["account.move"]
        shared = customers.filtered(lambda p: not p.company_id)
        if shared and Move.search_count([("company_id", "!=", company.id), ("partner_id", "in", shared.ids),
                                         ("state","=","posted"), ("move_type","in",["out_invoice","out_refund"])], limit=1):
            raise UserError(_("Member 360 STOP: shared contacts have posted sales in another company."))
        domain = [("company_id","=",company.id), ("state","=","posted")]
        invoices = Move.search(domain + [("move_type","=","out_invoice")])
        credits = Move.search(domain + [("move_type","=","out_refund")])
        inv_by_id = {i.id: i for i in invoices}
        refunds = {}
        invalid = 0
        for credit in credits:
            orig = credit.reversed_entry_id
            if not orig or orig.id not in inv_by_id or orig.move_type != "out_invoice" or orig.partner_id != credit.partner_id:
                invalid += 1
                continue
            refunds[orig.id] = refunds.get(orig.id, 0.0) + abs(credit.amount_untaxed_signed)
        if invalid:
            raise UserError(_("Member 360 STOP: unresolved linked credits (%s).") % invalid)
        over = sum(refunds.get(i.id, 0.0) > i.amount_untaxed_signed + .001 for i in invoices)
        if over:
            raise UserError(_("Member 360 STOP: over-refunded invoices (%s).") % over)
        today = datetime.now(_HK).date()
        cutoff = today - relativedelta(months=12)
        totals = {p.id: dict(first=False, last=False, amount=0.0, count=0, recent_amount=0.0, recent_count=0) for p in customers}
        missing_dates = 0
        for inv in invoices:
            if inv.partner_id.id not in customer_ids:
                continue
            r = totals[inv.partner_id.id]
            net = inv.amount_untaxed_signed - refunds.get(inv.id, 0.0)
            r["amount"] += net
            if inv.amount_untaxed_signed <= 0 or net <= .001:
                continue
            date = inv.invoice_date
            if not date:
                missing_dates += 1
                continue
            r["first"] = min(r["first"], date) if r["first"] else date
            r["last"] = max(r["last"], date) if r["last"] else date
            r["count"] += 1
            if cutoff <= date <= today:
                r["recent_amount"] += net
                r["recent_count"] += 1
        if missing_dates:
            raise UserError(_("Member 360 STOP: eligible invoices without dates (%s).") % missing_dates)
        updates = []
        for p in customers:
            r = totals[p.id]
            target = dict(x_studio_first_purchase_date=r["first"], x_studio_last_purchase_date=r["last"],
                          x_studio_12m_sales_amount=round(r["recent_amount"],2), x_studio_12m_sales_count=r["recent_count"],
                          x_studio_total_sales_amount=round(r["amount"],2), x_studio_total_sales_count=r["count"])
            delta = {}
            for field, value in target.items():
                old = p[field]
                if field in _AMOUNTS:
                    changed = abs((old or 0.0) - (value or 0.0)) > .005
                else:
                    changed = (old or False) != (value or False)
                if changed:
                    delta[field] = value
            if delta:
                updates.append((p,delta))
        if not dry_run:
            for p, delta in updates:
                p.with_context(_iw_member_calculation_token=_TOKEN).write(delta)
        summary = dict(customers=len(customers), invoices=len(invoices), credits=len(credits),
                       to_update=len(updates), unchanged=len(customers)-len(updates),
                       written=0 if dry_run else len(updates), dry_run=bool(dry_run))
        # Deliberately no customer ID/name, purchase amount, dates or PII.
        _logger.info("IW_MEMBER360 counts customers=%d invoices=%d credits=%d to_update=%d unchanged=%d written=%d dry_run=%s",
                     summary["customers"], summary["invoices"], summary["credits"], summary["to_update"],
                     summary["unchanged"], summary["written"], summary["dry_run"])
        return summary
