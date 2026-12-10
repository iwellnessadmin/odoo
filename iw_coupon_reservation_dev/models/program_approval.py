"""Opt-in, future-only native Coupon program revisions."""

from contextvars import ContextVar

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import SQL


_MARKETING = "iw_coupon_reservation_dev.group_coupon_marketing"
_MANAGER = "iw_coupon_reservation_dev.group_coupon_marketing_manager"
_REVISION_MODEL = "iw.coupon.program.revision"
_CONTROL_FIELDS = frozenset({
    "iw_coupon_family_id",
    "iw_coupon_base_revision_id",
    "iw_coupon_revision_id",
    "iw_coupon_current_revision_id",
    "iw_coupon_terms_epoch",
})
_PROGRAM_TERMS = (
    "name", "active", "program_type", "company_id", "currency_id", "pricelist_ids",
    "date_from", "date_to", "applies_on", "trigger", "limit_usage", "max_usage",
    "once_per_user", "sale_ok", "pos_ok", "ecommerce_ok", "portal_visible",
    "portal_point_name", "mail_template_id",
)
_RULE_TERMS = (
    "active", "mode", "code", "minimum_qty", "minimum_amount", "minimum_amount_tax_mode",
    "reward_point_amount", "reward_point_mode", "reward_point_split", "product_ids",
    "product_category_id", "product_tag_id", "product_domain",
)
_REWARD_TERMS = (
    "active", "description", "reward_type", "required_points", "discount", "discount_mode",
    "discount_applicability", "discount_max_amount", "discount_line_product_id",
    "discount_product_ids", "discount_product_category_id", "discount_product_tag_id",
    "discount_product_domain", "reward_product_id", "reward_product_tag_id",
    "reward_product_qty", "clear_wallet",
)
_MAIL_TERMS = ("active", "trigger", "points", "mail_template_id")
_DRAFT_CREATION = ContextVar("iw_coupon_draft_creation", default=None)
_APPROVAL = ContextVar("iw_coupon_approval", default=None)


def _snapshot_values(record, names):
    values = {}
    for name in names:
        field = record._fields.get(name)
        if field is None:
            continue
        value = record[name]
        if field.type in ("many2one", "one2many", "many2many"):
            value = sorted(value.ids)
        elif field.type == "date":
            value = fields.Date.to_string(value) if value else False
        values[name] = value
    return values


class IwCouponProgramRevision(models.Model):
    _name = _REVISION_MODEL
    _description = "Approved Coupon Program Revision"
    _order = "family_id, number desc"
    _check_company_auto = True

    family_id = fields.Many2one("loyalty.program", ondelete="restrict", required=True, check_company=True)
    program_id = fields.Many2one("loyalty.program", ondelete="restrict", required=True, check_company=True)
    company_id = fields.Many2one("res.company", ondelete="restrict", required=True, index=True)
    number = fields.Integer(required=True)
    scope = fields.Selection([("future_only", "Future Only")], required=True)
    approver_id = fields.Many2one("res.users", ondelete="restrict", required=True)
    approved_at = fields.Datetime(required=True)
    terms = fields.Json(required=True)

    _family_number_unique = models.Constraint(
        "UNIQUE(family_id, number)", "A family cannot have two identical approved revision numbers.",
    )
    _native_program_unique = models.Constraint(
        "UNIQUE(program_id)", "A native program can represent only one approved revision.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        approval = _APPROVAL.get()
        if not approval or len(vals_list) != 1 or (
            (self.env.cr, vals_list[0].get("program_id")) != approval
        ):
            raise AccessError(_("Approved Coupon revisions may only be created by the approval workflow."))
        return super().create(vals_list)

    def write(self, values):
        raise AccessError(_("An approved Coupon revision is immutable."))

    @api.ondelete(at_uninstall=False)
    def _unlink_except_approved_revision(self):
        if self:
            raise AccessError(_("An approved Coupon revision is immutable."))


class LoyaltyProgram(models.Model):
    _inherit = "loyalty.program"

    iw_coupon_family_id = fields.Many2one("loyalty.program", ondelete="restrict", readonly=True, copy=False)
    iw_coupon_base_revision_id = fields.Many2one(_REVISION_MODEL, ondelete="restrict", readonly=True, copy=False)
    iw_coupon_revision_id = fields.Many2one(_REVISION_MODEL, ondelete="restrict", readonly=True, copy=False)
    iw_coupon_current_revision_id = fields.Many2one(_REVISION_MODEL, ondelete="restrict", readonly=True, copy=False)
    iw_coupon_terms_epoch = fields.Integer(readonly=True, copy=False)

    def _iw_coupon_lock_terms(self):
        if not self:
            return
        ids = tuple(sorted(self.ids))
        self.flush_recordset(["iw_coupon_terms_epoch"])
        self.env.cr.execute(SQL(
            "SELECT id FROM loyalty_program WHERE id IN %s ORDER BY id FOR UPDATE", ids,
        ))
        self.env.cr.execute(SQL(
            "UPDATE loyalty_program SET iw_coupon_terms_epoch = COALESCE(iw_coupon_terms_epoch, 0) + 1 "
            "WHERE id IN %s", ids,
        ))
        self.invalidate_recordset(["iw_coupon_terms_epoch"], flush=False)

    def _iw_coupon_check_actor(self, group, operation):
        self.check_access(operation)
        if not self.env.user.has_group(group) or any(
            not program.company_id or program.company_id not in self.env.companies
            for program in self
        ):
            raise AccessError(_("You may only manage Coupon revisions for your allowed companies."))

    def _iw_coupon_check_draft_changes(self):
        managed = self.filtered("iw_coupon_family_id")
        if not managed:
            return
        managed._iw_coupon_check_actor(_MARKETING, "write")
        managed._iw_coupon_lock_terms()
        if any(program.iw_coupon_revision_id for program in managed):
            raise AccessError(_("Approved Coupon settings are immutable. Create a new draft."))

    def _iw_coupon_snapshot(self):
        self.ensure_one()
        program = self.sudo().with_context(lang="en_US", active_test=False)
        return {
            "program": _snapshot_values(program, _PROGRAM_TERMS),
            "rules": [
                {"id": rule.id, **_snapshot_values(rule, _RULE_TERMS)}
                for rule in program.rule_ids.sorted("id")
            ],
            "rewards": [
                {"id": reward.id, **_snapshot_values(reward, _REWARD_TERMS)}
                for reward in program.reward_ids.sorted("id")
            ],
            "communications": [
                {"id": plan.id, **_snapshot_values(plan, _MAIL_TERMS)}
                for plan in program.communication_plan_ids.sorted("id")
            ],
        }

    def _iw_coupon_approved_revision(self):
        self.ensure_one()
        program = self.sudo()
        if not program.iw_coupon_family_id:
            return self.env[_REVISION_MODEL].browse()
        revision = program.iw_coupon_revision_id
        if not revision or revision.program_id != program or revision.family_id != program.iw_coupon_family_id:
            raise UserError(_("A managed Coupon program requires an approved revision."))
        if revision.terms != program._iw_coupon_snapshot():
            raise UserError(_("The native Coupon terms do not match the approved revision."))
        return revision

    def _iw_coupon_require_issuance(self):
        self.ensure_one()
        program = self.sudo()
        family = program.iw_coupon_family_id
        if not family:
            return
        # Hold the family row until card creation completes. Approval physically
        # changes that row, so a stale PostgreSQL snapshot cannot issue after it.
        family.flush_recordset(["iw_coupon_current_revision_id"])
        program.flush_recordset(["active", "iw_coupon_revision_id"])
        self.env.cr.execute(SQL("SELECT id FROM loyalty_program WHERE id = %s FOR SHARE", family.id))
        family.invalidate_recordset(["iw_coupon_current_revision_id"], flush=False)
        revision = program._iw_coupon_approved_revision()
        if not program.active or revision != family.iw_coupon_current_revision_id:
            raise UserError(_("New Coupons may only be issued from the current approved revision."))

    @api.model_create_multi
    def create(self, vals_list):
        draft_creation = _DRAFT_CREATION.get()
        reset_controls = dict.fromkeys(_CONTROL_FIELDS, False)
        guarded = []
        for values in vals_list:
            supplied = _CONTROL_FIELDS.intersection(values)
            if supplied or any(
                f"default_{name}" in self.env.context for name in _CONTROL_FIELDS
            ):
                if (
                    supplied - {"iw_coupon_family_id", "iw_coupon_base_revision_id"}
                    or draft_creation != (self.env.cr, values.get("iw_coupon_family_id"))
                    or values.get("active") is not False
                ):
                    raise AccessError(_("Coupon approval fields can only be set by the controlled workflow."))
            guarded.append({**reset_controls, **values})
        return super().create(guarded)

    def write(self, values):
        if _CONTROL_FIELDS.intersection(values):
            raise AccessError(_("Coupon approval fields can only be set by the controlled workflow."))
        managed = self.filtered("iw_coupon_family_id")
        managed._iw_coupon_check_draft_changes()
        if managed and {"active", "company_id", "program_type", "coupon_ids"}.intersection(values):
            raise AccessError(_("Activation, company, program type and issued cards use controlled actions."))
        return super().write(values)

    def copy_data(self, default=None):
        draft_creation = _DRAFT_CREATION.get()
        if self.filtered("iw_coupon_family_id") and (
            not draft_creation or draft_creation[0] is not self.env.cr
        ):
            raise AccessError(_("Use the controlled workflow to create a draft from an approved Coupon program."))
        return super().copy_data(default)

    def update_field_translations(self, field_name, translations, source_lang=""):
        self._iw_coupon_check_draft_changes()
        return super().update_field_translations(field_name, translations, source_lang=source_lang)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_managed_coupon_program(self):
        if self.filtered("iw_coupon_family_id"):
            raise AccessError(_("Managed Coupon programs are retained for the approval audit trail."))

    def action_iw_coupon_create_draft(self):
        self.ensure_one()
        self._iw_coupon_check_actor(_MARKETING, "read")
        self.env["loyalty.program"].check_access("create")
        if self.program_type != "coupons":
            raise UserError(_("Only native Coupon programs are supported by this approval workflow."))
        family = self.iw_coupon_family_id or self
        current = family.sudo().iw_coupon_current_revision_id
        if current and self != current.program_id:
            raise UserError(_("Start a new draft from the current approved native program."))
        defaults = {
            "active": False,
            "iw_coupon_family_id": family.id,
            "iw_coupon_base_revision_id": current.id,
            **{name: False for name in ("pos_ok", "ecommerce_ok") if name in self._fields},
        }
        context = {key: value for key, value in self.env.context.items() if not key.startswith("default_")}
        token = _DRAFT_CREATION.set((self.env.cr, family.id))
        try:
            # Native reward copying provisions a discount-line product. Keep
            # that server operation scoped to this verified source and draft.
            draft = self.with_context(context).sudo().copy(defaults)
        finally:
            _DRAFT_CREATION.reset(token)
        return {"type": "ir.actions.act_window", "res_model": self._name, "res_id": draft.id, "view_mode": "form"}

    def action_iw_coupon_approve_draft(self):
        self.ensure_one()
        self._iw_coupon_check_actor(_MANAGER, "write")
        family = self.iw_coupon_family_id
        if not family:
            raise UserError(_("Create a managed Coupon draft first."))
        (family | self).sudo()._iw_coupon_lock_terms()
        if self.iw_coupon_revision_id:
            return True
        current = family.sudo().iw_coupon_current_revision_id
        if self.iw_coupon_base_revision_id != current:
            raise UserError(_("The approved revision changed. Start again from the current program."))
        draft = self.with_context(active_test=False)
        reward = draft.reward_ids
        if (
            self.active or self.program_type != "coupons" or self.trigger != "with_code"
            or self.applies_on != "current" or not draft.rule_ids or self.company_id != family.company_id
            or len(reward) != 1 or reward.reward_type != "discount" or reward.discount_mode != "per_order"
            or reward.discount_applicability != "order" or reward.clear_wallet
            or any(self[name] for name in ("pos_ok", "ecommerce_ok", "limit_usage", "once_per_user") if name in self._fields)
        ):
            raise UserError(_(
                "Approval requires an inactive, same-company Direct Sales draft with one fixed order discount "
                "and no shared issuance limit."
            ))
        if any(
            draft[name].filtered(lambda child: not child.active)
            for name in ("rule_ids", "reward_ids", "communication_plan_ids")
        ):
            raise UserError(_("Remove disabled draft settings before approving this Coupon revision."))
        token = _APPROVAL.set((self.env.cr, self.id))
        try:
            # Native activation synchronizes this revision's generated reward
            # product. The approval action already checks the original actor.
            super(LoyaltyProgram, self.sudo()).write({"active": True})
            revision = self.env[_REVISION_MODEL].sudo().create({
                "family_id": family.id,
                "program_id": self.id,
                "company_id": self.company_id.id,
                "number": current.number + 1,
                "scope": "future_only",
                "approver_id": self.env.uid,
                "approved_at": fields.Datetime.now(),
                "terms": self._iw_coupon_snapshot(),
            })
            super(LoyaltyProgram, self).write({"iw_coupon_revision_id": revision.id})
            super(LoyaltyProgram, family.sudo()).write({"iw_coupon_current_revision_id": revision.id})
        finally:
            _APPROVAL.reset(token)
        return True


class CouponProgramChild(models.AbstractModel):
    _name = "iw.coupon.program.child.guard"
    _description = "Protected Coupon Program Child"

    @api.model_create_multi
    def create(self, vals_list):
        default_program = (
            self.default_get(["program_id"]).get("program_id")
            if any("program_id" not in values for values in vals_list)
            else None
        )
        programs = self.env["loyalty.program"].browse([
            program for values in vals_list
            if (program := values.get("program_id", default_program))
        ])
        programs._iw_coupon_check_draft_changes()
        return super().create(vals_list)

    def write(self, values):
        programs = self.program_id | self.env["loyalty.program"].browse(values.get("program_id"))
        if (
            not programs or values != {"active": True}
            or _APPROVAL.get() != (self.env.cr, programs.id if len(programs) == 1 else None)
        ):
            programs._iw_coupon_check_draft_changes()
        return super().write(values)

    def unlink(self):
        self.program_id._iw_coupon_check_draft_changes()
        return super().unlink()

    def update_field_translations(self, field_name, translations, source_lang=""):
        self.program_id._iw_coupon_check_draft_changes()
        return super().update_field_translations(field_name, translations, source_lang=source_lang)


class LoyaltyRule(models.Model):
    _name = "loyalty.rule"
    _inherit = ["iw.coupon.program.child.guard", "loyalty.rule"]


class LoyaltyReward(models.Model):
    _name = "loyalty.reward"
    _inherit = ["iw.coupon.program.child.guard", "loyalty.reward"]


class LoyaltyMail(models.Model):
    _name = "loyalty.mail"
    _inherit = ["iw.coupon.program.child.guard", "loyalty.mail"]
