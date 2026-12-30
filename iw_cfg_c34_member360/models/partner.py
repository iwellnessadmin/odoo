import logging
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from dateutil.relativedelta import relativedelta
from odoo import api, fields, models, _, SUPERUSER_ID
from odoo.exceptions import AccessError, UserError

_logger = logging.getLogger(__name__)
_GROUP = "iw_cfg_c34_member360.group_member360_service"
# identity token is deliberately not a serializable context flag. Only the
# private calculation path below has this object.
_TOKEN = object()
# Distinct, process-local capability minted only by the exact native ir.cron
# callback after binding, executor, action and company configuration checks.
# A serializable context flag, direct server-action run, or arbitrary admin
# method invocation cannot manufacture either capability.
_ADMIN_CRON_TOKEN = object()
_ADMIN_CRON_KEY = "_iw_member360_admin_cron_capability"
_CRON_XMLID = "iw_cfg_replay.member360_nightly_cron_inactive"
_ACTION_XMLID = "iw_cfg_replay.member360_nightly_action"
_LEGACY_XMLID = "iw_cfg_replay.member360_service_inactive"
_ACTION_CODE = "model._iw_member360_recalculate()"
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

def _iw_config_ref(env, xid):
    # Bounded read-only lookup of the fixed configuration aliases. The
    # scheduler user identity is never elevated for authorization or execution.
    record = env.ref(xid, raise_if_not_found=False)
    return record.sudo() if record else record

def next_02_hkt(now_utc=None):
    now = (now_utc or datetime.now(timezone.utc)).astimezone(_HK)
    nxt = datetime.combine(now.date(), time(2), tzinfo=_HK)
    if nxt <= now:
        nxt += timedelta(days=1)
    return nxt.astimezone(timezone.utc).replace(tzinfo=None)

class ResPartner(models.Model):
    _inherit = "res.partner"

    iw_legacy_origin = fields.Boolean(string="Legacy customer", copy=False, readonly=True)
    iw_legacy_since = fields.Date(string="Legacy Customer Created Date", copy=False)
    iw_legacy_first_purchase = fields.Date(string="Legacy First Purchase Date", copy=False)
    iw_legacy_last_purchase = fields.Date(string="Legacy Last Purchase Date", copy=False)
    iw_legacy_admin = fields.Boolean(compute="_compute_iw_legacy_admin")

    @api.depends_context("uid")
    def _compute_iw_legacy_admin(self):
        allowed = self._iw_legacy_admin_allowed()
        for partner in self:
            partner.iw_legacy_admin = allowed

    @api.model
    def _iw_legacy_admin_allowed(self):
        admin = _iw_config_ref(self.env, "base.user_admin")
        return bool(admin and admin.active and self.env.uid == admin.id and not self.env.su
                    and self.env.uid != SUPERUSER_ID)

    @api.model
    def _iw_legacy_is_customer(self, partner):
        customer = self.env.ref("studio_customization.contact_role_customer", raise_if_not_found=False)
        if not customer:
            raise UserError(_("Customer Contact Group configuration is missing."))
        return not partner.parent_id and partner.x_studio_contact_group.ids == customer.ids

    @api.model
    def _iw_legacy_validate_number(self, value):
        if not isinstance(value, str) or not value or value != value.strip() or any(ord(c) < 32 for c in value):
            raise UserError(_("Enter the exact historical Customer No. without surrounding whitespace."))
        # Include inactive partners and all company scopes; do not expose matched contact data.
        self.env.cr.execute("""
            SELECT 1 FROM res_partner
             WHERE lower(btrim(x_studio_customer_no)) = lower(btrim(%s))
             LIMIT 1
        """, (value,))
        if self.env.cr.fetchone():
            raise UserError(_("This Customer No. already exists."))

    @api.model
    def _iw_legacy_validate_dates(self, vals):
        historical = {}
        today = datetime.now(_HK).date()
        for field in ("iw_legacy_since", "iw_legacy_first_purchase", "iw_legacy_last_purchase"):
            try:
                historical[field] = fields.Date.to_date(vals.get(field)) if vals.get(field) else False
            except (TypeError, ValueError):
                raise UserError(_("Enter a valid historical date.")) from None
            if historical[field] and historical[field] > today:
                raise UserError(_("Historical dates cannot be in the future."))
        first, last = historical["iw_legacy_first_purchase"], historical["iw_legacy_last_purchase"]
        if first and last and first > last:
            raise UserError(_("First Purchase Date cannot be after Last Purchase Date."))
        return historical

    def _iw_legacy_assign_number(self):
        """Called only from guarded create/write, for an unnumbered top-level Customer."""
        self.ensure_one()
        if self.x_studio_customer_no or not self._iw_legacy_is_customer(self):
            return
        self.check_access("write")
        locked = self.try_lock_for_update()
        if not locked:
            raise UserError(_("Customer Number is being assigned. Retry the operation."))
        locked.invalidate_recordset(["x_studio_customer_no", "x_studio_contact_group", "parent_id", "company_id"])
        if locked.x_studio_customer_no or not locked._iw_legacy_is_customer(locked):
            return
        company = locked.company_id or locked.env.company
        seq = locked.env.ref("studio_customization.customer_number_sequence", raise_if_not_found=False)
        if not seq:
            raise UserError(_("Approved Customer Number sequence is unavailable."))
        seq = seq.sudo().with_company(company)
        if not seq.active or seq.company_id != company or seq.prefix != "C%(year)s" or seq.padding != 5 or not seq.use_date_range:
            raise UserError(_("Approved Customer Number sequence configuration is invalid."))
        # Skip any legacy number already occupying a generated number. The unique
        # index independently enforces concurrent inserts and all archived contacts.
        for _attempt in range(50):
            value = seq.next_by_id(sequence_date=datetime.now(_HK).date())
            if not value:
                raise UserError(_("Customer Number sequence returned no value."))
            locked.env.cr.execute("""
                SELECT 1 FROM res_partner
                 WHERE lower(btrim(x_studio_customer_no)) = lower(btrim(%s))
                 LIMIT 1
            """, (value,))
            if not locked.env.cr.fetchone():
                # Do not use sudo to write the partner or a public context bypass.
                super(ResPartner, locked).write({"x_studio_customer_no": value})
                return
        raise UserError(_("Too many Customer Number conflicts. Ask the Administrator to check the sequence."))

    @api.model
    def _iw_legacy_install_controls(self):
        """Private install/upgrade data hook, never callable through public RPC."""
        if not self.env.su:
            raise AccessError(_("Module installation privileges are required."))
        if self._fields["x_studio_customer_no"].type != "char":
            raise UserError(_("Customer Number field schema mismatch."))
        self.env.cr.execute("""
            SELECT count(*) FROM (
                SELECT lower(btrim(x_studio_customer_no)) FROM res_partner
                 WHERE nullif(btrim(x_studio_customer_no), '') IS NOT NULL
                 GROUP BY 1 HAVING count(*) > 1
            ) d
        """)
        if self.env.cr.fetchone()[0]:
            raise UserError(_("Duplicate Customer Numbers exist; stop before activating numbering."))
        self.env.cr.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS iw_customer_no_normalized_unique
                ON res_partner (lower(btrim(x_studio_customer_no)))
             WHERE nullif(btrim(x_studio_customer_no), '') IS NOT NULL
        """)
        self.env.cr.execute("""
            SELECT i.indisunique, i.indisvalid, pg_get_indexdef(i.indexrelid)
              FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid
             WHERE c.relname='iw_customer_no_normalized_unique'
               AND i.indrelid='res_partner'::regclass
        """)
        idx = self.env.cr.fetchone()
        if not idx or not idx[0] or not idx[1] or "lower(btrim(" not in idx[2] or "x_studio_customer_no" not in idx[2] or "WHERE" not in idx[2]:
            raise UserError(_("Customer Number uniqueness index is invalid."))
        seq = self.env.ref("studio_customization.customer_number_sequence", raise_if_not_found=False)
        rule = self.env.ref("studio_customization.generate_customer_no_9bd5712f-d604-4cff-8ff9-12f4d2a90c30", raise_if_not_found=False)
        company = self.env.ref("base.main_company", raise_if_not_found=False)
        if not seq or not rule or not company or seq.company_id != company or seq.prefix != "C%(year)s" or seq.padding != 5 or not seq.use_date_range or rule.active:
            raise UserError(_("Customer numbering controls do not match the approved baseline."))
        # The guarded ORM implementation replaces the old inactive automation.
        # Never activate the old rule as well, reset counters, or touch other sequences.
        if not seq.active:
            seq.write({"active": True})

    @api.model
    def _iw_member_service(self):
        return self.env.uid != SUPERUSER_ID and self.env.user.has_group(_GROUP)

    @api.model
    def _iw_member_admin_cron(self):
        if self.env.context.get(_ADMIN_CRON_KEY) is not _ADMIN_CRON_TOKEN:
            return False
        admin = _iw_config_ref(self.env, "base.user_admin")
        return bool(admin and admin.active and self.env.uid == admin.id and self.env.uid != SUPERUSER_ID)

    @api.model
    def _iw_member_legacy_calculation(self):
        # Backward-compatible while the approved legacy cron is still running
        # as the exact legacy account; fail closed after the controlled cutover.
        if not self._iw_member_service():
            return False
        user = self.env.user
        svc = _iw_config_ref(self.env, _LEGACY_XMLID)
        cron = _iw_config_ref(self.env, _CRON_XMLID)
        action = _iw_config_ref(self.env, _ACTION_XMLID)
        return bool(svc and cron and action and user.active and user == svc
                    and cron.active and cron.user_id == svc
                    and cron.ir_actions_server_id == action
                    and action.state == "code" and action.code.strip() == _ACTION_CODE)

    @api.model
    def _iw_member_token_ok(self):
        return (self._iw_member_service() or self._iw_member_admin_cron()) and self.env.context.get("_iw_member_calculation_token") is _TOKEN

    def _iw_member_guard(self, vals_list, check_context=False):
        protected = set(_METRICS)
        has_metrics = any(protected.intersection(vals) for vals in vals_list)
        has_defaults = check_context and any("default_" + k in self.env.context for k in protected)
        if (has_metrics or has_defaults) and not self._iw_member_token_ok():
            raise AccessError(_("Purchase Info values can only be changed by the approved calculation service."))
        if (self._iw_member_service() or self._iw_member_admin_cron()) and (
            not self._iw_member_token_ok() or any(set(vals) - protected for vals in vals_list)
        ):
            raise AccessError(_("The calculation service cannot directly edit contact records."))

    @api.model_create_multi
    def create(self, vals_list):
        self._iw_member_guard(vals_list, check_context=True)
        if self._iw_member_service() or self._iw_member_admin_cron():
            raise AccessError(_("The calculation service cannot create contacts."))
        keys = {"x_studio_customer_no", "iw_legacy_origin", "iw_legacy_since",
                "iw_legacy_first_purchase", "iw_legacy_last_purchase"}
        if any("default_" + k in self.env.context for k in keys | {"x_studio_cust_create_date"}):
            raise AccessError(_("Customer identity cannot be supplied through context defaults."))
        prepared = []
        # Force safe defaults and reject manual customer identifiers on non-Administrator create.
        for values in vals_list:
            vals = dict(values)
            manual = vals.get("x_studio_customer_no") or False
            if vals.get("iw_legacy_origin"):
                raise AccessError(_("Legacy Customer status is controlled by the server."))
            dates = self._iw_legacy_validate_dates(vals)
            if manual or any(dates.values()):
                if not manual or not self._iw_legacy_admin_allowed():
                    raise AccessError(_("Only the Administrator may create a customer with legacy identity and dates."))
                self._iw_legacy_validate_number(manual)
            vals.update(dates)
            vals["x_studio_customer_no"] = manual
            vals["iw_legacy_origin"] = bool(manual)
            if dates["iw_legacy_since"]:
                vals["x_studio_cust_create_date"] = dates["iw_legacy_since"]
            elif vals.get("x_studio_cust_create_date"):
                raise AccessError(_("Use Legacy Customer Created Date for historical customers."))
            else:
                # Do not inherit a business date from context or ir.default.
                vals["x_studio_cust_create_date"] = False
            # Preserve security: business dates are seeded by validated legacy inputs
            # only. Money and purchase counts are always initialized to zero.
            zeros = {k: False if typ == "date" else 0 for k, typ in _METRICS.items() if k in self._fields}
            zeros["x_studio_first_purchase_date"] = dates["iw_legacy_first_purchase"]
            zeros["x_studio_last_purchase_date"] = dates["iw_legacy_last_purchase"]
            vals.update(zeros)
            prepared.append(vals)
        records = super().create(prepared)
        for p in records:
            is_customer = p._iw_legacy_is_customer(p)
            if p.iw_legacy_origin and not is_customer:
                raise UserError(_("Legacy Customer No. may only be assigned to a top-level Customer."))
            if is_customer:
                p._iw_legacy_assign_number()
                if not p.x_studio_cust_create_date:
                    # Only business date; Odoo technical create_date is not edited.
                    created = p.create_date.replace(tzinfo=timezone.utc).astimezone(_HK).date()
                    super(ResPartner, p).write({"x_studio_cust_create_date": created})
        return records

    def write(self, vals):
        self._iw_member_guard([vals])
        legacy = {"iw_legacy_origin", "iw_legacy_since", "iw_legacy_first_purchase", "iw_legacy_last_purchase"}
        if legacy.intersection(vals):
            if any(any((p[k] or False) != (fields.Date.to_date(vals[k]) if k != "iw_legacy_origin" and vals[k] else vals[k] or False)
                       for k in legacy.intersection(vals)) for p in self):
                raise AccessError(_("Legacy identity and historical source dates are locked after creation."))
        if "x_studio_customer_no" in vals:
            if any((p.x_studio_customer_no or False) != (vals["x_studio_customer_no"] or False) for p in self):
                raise AccessError(_("Customer Number is locked after creation."))
        if "x_studio_cust_create_date" in vals:
            target = fields.Date.to_date(vals["x_studio_cust_create_date"]) if vals["x_studio_cust_create_date"] else False
            for p in self:
                if (p.x_studio_cust_create_date or False) == target:
                    continue
                # Keep the approved native Set Customer Created Date automation
                # compatible: it can initialize only a blank date to the actual
                # technical creation date in Hong Kong, never backdate or overwrite.
                actual = p.create_date.replace(tzinfo=timezone.utc).astimezone(_HK).date() if p.create_date else False
                if p.iw_legacy_since or p.x_studio_cust_create_date or not target or target != actual:
                    raise AccessError(_("Customer Created Date is locked; use Legacy Customer Created Date when creating an old customer."))
        result = super().write(vals)
        # A contact that becomes a top-level Customer later receives a number
        # from the controlled source, never a manually edited number.
        if {"x_studio_contact_group", "parent_id"}.intersection(vals):
            for p in self:
                p._iw_legacy_assign_number()
        return result

    def unlink(self):
        if self._iw_member_service() or self._iw_member_admin_cron():
            raise AccessError(_("The calculation service cannot delete contacts."))
        return super().unlink()

    def copy_data(self, default=None):
        self._iw_member_guard([default or {}], check_context=True)
        out = super().copy_data(default)
        for vals in out:
            for k in set(_METRICS) | {"iw_legacy_origin", "iw_legacy_since", "iw_legacy_first_purchase",
                                      "iw_legacy_last_purchase", "x_studio_customer_no", "x_studio_cust_create_date"}:
                vals.pop(k, None)
        return out

    @api.model
    def _iw_member_next_02_hkt(self):
        return next_02_hkt()

    @api.model
    def _iw_member360_recalculate(self, dry_run=False):
        """Private server-action target. No arbitrary record/field input."""
        user = self.env.user
        legacy = (self._iw_member_legacy_calculation()
                  and not user.has_group("base.group_system")
                  and not user.has_group("account.group_account_manager"))
        if not (legacy or self._iw_member_admin_cron()):
            raise AccessError(_("Member 360 requires the approved scheduler execution path; direct calculation is not allowed."))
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
            # Source dates supplement only dates, never accounting amounts or counts.
            first_dates = [d for d in (r["first"], p.iw_legacy_first_purchase) if d]
            last_dates = [d for d in (r["last"], p.iw_legacy_last_purchase) if d]
            target = dict(x_studio_first_purchase_date=min(first_dates) if first_dates else False,
                          x_studio_last_purchase_date=max(last_dates) if last_dates else False,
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

class IrCron(models.Model):
    _inherit = "ir.cron"

    def _iw_member360_admin_cron_admitted(self, server_action_id):
        """Admit only the established Member 360 cron/action pair, not a context flag.

        The private Odoo scheduler callback supplies both the record and action
        identity; native direct server-action calls never pass through here.
        Company/HKD and customer/refund validation remain in the calculation.
        """
        self.ensure_one()
        cron = _iw_config_ref(self.env, _CRON_XMLID)
        action = _iw_config_ref(self.env, _ACTION_XMLID)
        admin = _iw_config_ref(self.env, "base.user_admin")
        company = _iw_config_ref(self.env, "base.main_company")
        return bool(cron and action and admin and company and self.id == cron.id
                    and admin.active and self.env.uid == admin.id and self.env.uid != SUPERUSER_ID
                    and self.env.context.get("cron_id") == self.id
                    and self.env.context.get("cron_end_time") is not None
                    and self.active and self.user_id == admin
                    and admin.company_id == company and admin.company_ids == company
                    and self.env.company == company and company.name == _COMPANY_NAME
                    and company.currency_id.name == "HKD" and company.account_fiscal_country_id.code == "HK"
                    and self.interval_number == 1 and self.interval_type == "days"
                    and self.ir_actions_server_id == action and server_action_id == action.id
                    and action.model_id.model == "res.partner" and action.state == "code"
                    and action.code.strip() == _ACTION_CODE)

    def _callback(self, cron_name, server_action_id):
        """Mint the non-serializable capability only on the native callback.

        Preserve the native callback's flushing, commit, rollback, logging and
        scheduler lifecycle, and leave every other scheduled action unchanged.
        The existing dedicated service can run until the guarded switch.
        """
        self.ensure_one()
        cron = _iw_config_ref(self.env, _CRON_XMLID)
        if not cron or self.id != cron.id:
            return super()._callback(cron_name, server_action_id)
        admin = _iw_config_ref(self.env, "base.user_admin")
        config = self.sudo()
        if admin and config.user_id == admin:
            if not self._iw_member360_admin_cron_admitted(server_action_id):
                raise AccessError(_("Member 360 STOP: the approved Administrator scheduler binding or scope is invalid."))
            # Only native scheduler code reaches this private callback. Do not
            # expose a context flag or a public method as an authorization path.
            authorized = self.with_context(**{_ADMIN_CRON_KEY: _ADMIN_CRON_TOKEN})
            return super(IrCron, authorized)._callback(cron_name, server_action_id)
        # Until cutover, leave the legacy execution mechanism in place; the
        # existing member360 method rechecks exact user/cron/action identity.
        # If a different user is configured it must not run a modified action.
        svc = _iw_config_ref(self.env, _LEGACY_XMLID)
        action = _iw_config_ref(self.env, _ACTION_XMLID)
        if not (svc and action and svc.active and config.active and config.user_id == svc
                and self.env.uid == svc.id and config.ir_actions_server_id == action
                and server_action_id == action.id and action.model_id.model == "res.partner"
                and action.state == "code" and action.code.strip() == _ACTION_CODE):
            raise AccessError(_("Member 360 STOP: unapproved scheduler executor or action."))
        return super()._callback(cron_name, server_action_id)
