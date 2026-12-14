from odoo import Command, _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .attribution_policy import CreatorAccess, InvoiceEvidence, creator_access, draft_invoice_source


CREATOR = "iw_order_creator_id"
REVISION = "iw_attribution_revision"
CUSTOMER_MASTER = "iw_so_invoice_status.group_customer_master"
OWNER_INPUTS = {"user_id", "partner_id", "company_id"}
ERROR_EDIT = "Order Creator cannot be changed on this document."
_DRAFT_RESET_TOKEN = object()


def _ordinary(records):
    return records.sudo(False)


def _can_manage_owner(env):
    user = env.user
    return user.has_group("base.group_system") or (
        bool(env.ref(CUSTOMER_MASTER, raise_if_not_found=False)) and user.has_group(CUSTOMER_MASTER)
    )


def _tracked(records):
    return records.with_context(mail_notrack=False, tracking_disable=False)


class InvoiceAttribution(models.Model):
    _name = "iw.invoice.attribution"
    _description = "Posted invoice attribution"
    _check_company_auto = True

    move_id = fields.Many2one("account.move", required=True, ondelete="cascade", check_company=True)
    company_id = fields.Many2one("res.company", required=True, ondelete="restrict", index=True)
    order_ids = fields.Many2many("sale.order", check_company=True)
    owner_id = fields.Many2one("res.users", ondelete="restrict")
    creator_id = fields.Many2one("res.users", ondelete="restrict")
    lock_active = fields.Boolean(default=True)
    origin = fields.Selection([("posted", "At posting"), ("baseline", "Legacy baseline")], required=True)

    _unique_move = models.Constraint("UNIQUE(move_id)", "Only one current attribution is allowed per invoice.")


class PartnerAttribution(models.Model):
    _inherit = "res.partner"

    user_id = fields.Many2one(tracking=True)

    @api.model_create_multi
    def create(self, vals_list):
        if not _can_manage_owner(self.env):
            default_owner = self.env.context.get("default_user_id")
            if any(vals.get("user_id", default_owner) not in (False, None, self.env.uid)
                   for vals in vals_list):
                raise AccessError(_("Only an Administrator or Customer Master may assign another Customer Owner."))
        return super().create(vals_list)

    def write(self, vals):
        if "user_id" in vals:
            self.check_access("write")
            changed = self.filtered(lambda partner: partner.user_id.id != vals["user_id"])
            if changed and not _can_manage_owner(self.env):
                raise AccessError(_("Only an Administrator or Customer Master may change Customer Owner."))
            if changed:
                return super(PartnerAttribution, _tracked(self)).write(vals)
        return super().write(vals)


class SaleAttribution(models.Model):
    _inherit = "sale.order"

    iw_attribution_revision = fields.Integer(copy=False, default=0)
    iw_can_change_order_creator = fields.Boolean(compute="_compute_iw_can_change_order_creator")

    @api.depends(
        CREATOR, "company_id", "user_id", "partner_id.commercial_partner_id.user_id",
        "order_line.invoice_lines.move_id.state", "order_line.invoice_lines.move_id.posted_before",
    )
    @api.depends_context("uid", "company")
    def _compute_iw_can_change_order_creator(self):
        editable = (CreatorAccess.NATIVE_WRITE, CreatorAccess.CUSTOMER_OWNER_FIELD_ONLY)
        for order in self:
            order.iw_can_change_order_creator = bool(
                order.id and order._iw_creator_verdict(order, order.sudo().iw_order_creator_id) in editable
            )

    def action_iw_set_order_creator(self, creator_id):
        self.ensure_one()
        self._iw_correct_creator(self, creator_id)

    def _iw_lock_attribution(self):
        if not self:
            return
        self.env.cr.execute(
            "SELECT id FROM sale_order WHERE id IN %s ORDER BY id FOR UPDATE",
            (tuple(self.ids),),
        )
        # Make a concurrent transaction re-read instead of making its decision
        # from a snapshot older than the other invoice or order update.
        self.env.cr.execute(
            "UPDATE sale_order SET iw_attribution_revision = COALESCE(iw_attribution_revision, 0) + 1 WHERE id IN %s",
            (tuple(self.ids),),
        )
        self.invalidate_recordset([REVISION, CREATOR, "partner_id", "user_id", "company_id"])

    def _iw_invoices_for_lock(self):
        self.ensure_one()
        order = self.sudo()
        company_filter = lambda move: move.company_id == order.company_id and move.move_type == "out_invoice"
        current = order.order_line.invoice_lines.move_id
        prior = order.env["iw.invoice.attribution"].search([
            ("company_id", "=", order.company_id.id), ("order_ids", "in", order.ids),
        ]).move_id
        return (current | prior).filtered(company_filter)

    def _iw_creator_verdict(self, entry, target):
        self.ensure_one()
        actor = _ordinary(self).env
        order = self.sudo()
        company = order.company_id
        actor_has_company = company.id in actor.companies.ids
        if actor_has_company:
            owner = order.partner_id.commercial_partner_id.user_id.id
        else:
            owner = False
        return creator_access(
            actor_id=actor.uid, actor_is_internal=not actor.user.share and actor.user.active,
            actor_has_company_access=actor_has_company,
            can_use_order_entry=entry.has_access("read"),
            has_native_order_write=_ordinary(self).has_access("write"),
            customer_owner_id=owner,
            target_is_eligible=bool(target and target.active and not target.share and company in target.company_ids),
            linked_invoices=tuple(
                InvoiceEvidence(
                    "posted" if move.state == "draft" and move._iw_attribution_snapshot().lock_active
                    else move.state,
                    move.posted_before,
                )
                for move in order._iw_invoices_for_lock()
            ) if actor_has_company else (),
        )

    def _iw_validate_creator_edit(self, entry, creator_id, *, owner_path=False):
        self.ensure_one()
        entry.check_access("read")
        if entry._name == "account.move" and entry._iw_draft_source_for_creator().ids != self.ids:
            raise AccessError(_(ERROR_EDIT))
        if type(creator_id) is not int or creator_id <= 0:
            raise ValidationError(_("Select a valid internal Order Creator."))
        target = self.env["res.users"].sudo().browse(creator_id).exists()
        access = self._iw_creator_verdict(entry, target)
        if access == CreatorAccess.POSTED_LOCK:
            raise UserError(_("Order Creator is locked by an associated invoice."))
        if access == CreatorAccess.NATIVE_WRITE or (
            owner_path and access == CreatorAccess.CUSTOMER_OWNER_FIELD_ONLY
        ):
            return access
        raise AccessError(_(ERROR_EDIT))

    def _iw_correct_creator(self, entry, creator_id):
        self.ensure_one()
        with self.env.cr.savepoint():
            self._iw_validate_creator_edit(entry, creator_id, owner_path=True)
            self._iw_lock_attribution()
            contact = self.sudo().partner_id.commercial_partner_id
            self.env.cr.execute("SELECT id FROM res_partner WHERE id = %s FOR SHARE", (contact.id,))
            contact.invalidate_recordset(["user_id"])
            access = self._iw_validate_creator_edit(entry, creator_id, owner_path=True)
            if self.sudo().iw_order_creator_id.id == creator_id:
                return
            # Exactly one field can be written after the independently checked owner path.
            order = self.sudo() if access == CreatorAccess.CUSTOMER_OWNER_FIELD_ONLY else _ordinary(self)
            super(SaleAttribution, _tracked(order)).write({CREATOR: creator_id})

    @api.model_create_multi
    def create(self, vals_list):
        if "default_" + REVISION in self.env.context or any(REVISION in vals for vals in vals_list):
            raise AccessError(_("Attribution revision is managed by Odoo."))
        if not _can_manage_owner(self.env):
            for vals in vals_list:
                partner_id = vals.get("partner_id") or self.env.context.get("default_partner_id")
                partner = self.env["res.partner"].browse(partner_id).exists()
                explicit = vals.get("user_id", self.env.context.get("default_user_id"))
                if explicit and explicit != (partner.user_id.id or self.env.uid):
                    raise AccessError(_("Use the existing Customer Owner when preparing the order."))
        return super().create(vals_list)

    def write(self, vals):
        if REVISION in vals:
            raise AccessError(_("Attribution revision is managed by Odoo."))
        if not self or not ({CREATOR} | OWNER_INPUTS) & vals.keys():
            return super().write(vals)
        self.check_access("write")
        if CREATOR in vals and OWNER_INPUTS & vals.keys():
            raise ValidationError(_("Save the Order Creator and Customer Owner changes separately."))
        with self.env.cr.savepoint():
            self._iw_lock_attribution()
            if CREATOR in vals:
                for order in self:
                    if order.iw_order_creator_id.id != vals[CREATOR]:
                        order._iw_validate_creator_edit(_ordinary(order), vals[CREATOR])
                return super(SaleAttribution, _tracked(self)).write(vals)

            previous = {order.id: order.user_id.id for order in self}
            if "user_id" in vals and not _can_manage_owner(self.env):
                if any(owner_id != vals["user_id"] for owner_id in previous.values()):
                    raise AccessError(_("Only an Administrator or Customer Master may change Customer Owner."))
            for order in self:
                invoices = order._iw_invoices_for_lock()
                for move in invoices.filtered(lambda invoice: invoice.state == "posted"):
                    if not move._iw_attribution_snapshot():
                        move._iw_capture_attribution("baseline")
            result = super(SaleAttribution, _tracked(self)).write(vals)
            if not _can_manage_owner(self.env) and any(
                order.user_id.id != previous[order.id] for order in self
            ):
                raise AccessError(_("Only an Administrator or Customer Master may change Customer Owner."))
            return result

    def action_iw_change_creator(self):
        self.ensure_one()
        self.check_access("read")
        return self.env["iw.creator.edit"]._iw_open_for(self)


class MoveAttribution(models.Model):
    _inherit = "account.move"

    def _iw_attribution_snapshot(self):
        self.ensure_one()
        return self.env["iw.invoice.attribution"].sudo().search([
            ("move_id", "=", self.id), ("company_id", "=", self.sudo().company_id.id),
        ], limit=1)

    def _iw_source_orders(self):
        self.ensure_one()
        move = self.sudo()
        lines = move.invoice_line_ids.filtered(lambda line: line.display_type == "product")
        orders = lines.sale_line_ids.order_id
        same_company = orders.filtered(lambda order: order.company_id == move.company_id)
        complete = bool(
            lines and orders == same_company
            and all(line.sale_line_ids for line in lines)
            and all(line.company_id == move.company_id for line in lines.sale_line_ids)
        )
        return same_company, complete

    def _iw_capture_attribution(self, origin):
        self.ensure_one()
        move = self.sudo()
        if move.state != "posted" or move.move_type != "out_invoice":
            return
        orders, complete = move._iw_source_orders()
        source = orders if complete and len(orders) == 1 else move.env["sale.order"]
        existing = move._iw_attribution_snapshot()
        vals = {
            "order_ids": [Command.set(orders.ids)],
            "owner_id": source.user_id.id,
            "creator_id": source.iw_order_creator_id.id,
            "origin": origin,
            "lock_active": True,
        }
        if existing:
            existing.write(vals)
        else:
            move.env["iw.invoice.attribution"].create(dict(vals, move_id=move.id, company_id=move.company_id.id))

    def _post(self, soft=True):
        self.check_access("write")
        customer_invoices = self.filtered(lambda move: move.move_type == "out_invoice" and move.state != "posted")
        orders = self.env["sale.order"].sudo()
        for move in customer_invoices:
            orders |= move._iw_source_orders()[0]
        orders._iw_lock_attribution()
        result = super()._post(soft=soft)
        for move in customer_invoices.filtered(lambda invoice: invoice.state == "posted"):
            move._iw_capture_attribution("posted")
        return result

    def button_draft(self):
        self.check_access("write")
        orders = self.env["sale.order"].sudo()
        for move in self.filtered(lambda invoice: invoice.move_type == "out_invoice"):
            orders |= move._iw_source_orders()[0] | move._iw_attribution_snapshot().order_ids
        orders._iw_lock_attribution()
        allowed = self.with_context(iw_reset_invoice_token=_DRAFT_RESET_TOKEN)
        result = super(MoveAttribution, allowed).button_draft()
        for move in self.filtered(lambda invoice: invoice.move_type == "out_invoice" and invoice.state == "draft"):
            move._iw_attribution_snapshot().write({"lock_active": False})
        return result

    def write(self, vals):
        if vals.get("state") == "draft" and self.env.context.get("iw_reset_invoice_token") is not _DRAFT_RESET_TOKEN:
            if any(move.move_type == "out_invoice" and move.state != "draft" and move.posted_before
                   for move in self):
                raise UserError(_("Use Reset to Draft to reopen a posted customer invoice."))
        if "posted_before" in vals and not vals["posted_before"]:
            if any(move.move_type == "out_invoice" and move.posted_before for move in self):
                raise UserError(_("The posting history of a customer invoice cannot be cleared."))
        return super().write(vals)

    def _iw_draft_source_for_creator(self):
        self.ensure_one()
        self.check_access("read")
        if self.move_type != "out_invoice":
            raise AccessError(_(ERROR_EDIT))
        orders, complete = self._iw_source_orders()
        order_id = draft_invoice_source(
            state=self.state, can_use_invoice_entry=True,
            has_company_access=self.company_id in self.env.companies,
            attribution_is_complete=complete, order_ids=tuple(orders.ids),
        )
        if not order_id:
            raise UserError(_("This draft invoice has no single verified sales order."))
        return _ordinary(orders)

    def action_iw_change_creator(self):
        self.ensure_one()
        self.check_access("read")
        return self.env["iw.creator.edit"]._iw_open_for(self)


class CreatorEdit(models.TransientModel):
    _name = "iw.creator.edit"
    _description = "Edit order creator"

    order_id = fields.Many2one("sale.order", readonly=True)
    move_id = fields.Many2one("account.move", readonly=True)
    company_id = fields.Many2one("res.company", required=True, readonly=True)
    creator_id = fields.Many2one("res.users", required=True, string="Order Creator")

    @api.model
    def _iw_open_for(self, entry):
        order = entry._iw_draft_source_for_creator() if entry._name == "account.move" else entry
        current = order.sudo().iw_order_creator_id
        order._iw_validate_creator_edit(entry, current.id, owner_path=True)
        values = {
            "company_id": order.sudo().company_id.id,
            "creator_id": current.id,
            "move_id" if entry._name == "account.move" else "order_id": entry.id,
        }
        wizard = self.create(values)
        return {
            "type": "ir.actions.act_window", "name": _("Change Order Creator"),
            "res_model": self._name, "view_mode": "form", "target": "new", "res_id": wizard.id,
        }

    def action_apply(self):
        self.ensure_one()
        self.check_access("write")
        if bool(self.move_id) == bool(self.order_id):
            raise ValidationError(_("Select exactly one source document."))
        entry = self.move_id or self.order_id
        order = self.move_id._iw_draft_source_for_creator() if self.move_id else self.order_id
        order._iw_correct_creator(entry, self.creator_id.id)
        return {"type": "ir.actions.act_window_close"}
