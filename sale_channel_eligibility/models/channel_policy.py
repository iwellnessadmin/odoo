import re

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.fields import Domain


def _channel_domain(channel):
    if not channel or not channel.active:
        return Domain("id", "=", False)
    return Domain("allowed_sale_channel_ids", "in", channel.ids)


class SaleChannelPolicy(models.Model):
    _name = "sale.channel.policy"
    _description = "Sales Channel"
    _order = "code"

    name = fields.Char(required=True, translate=True)
    code = fields.Char(required=True, copy=False, index=True)
    active = fields.Boolean(default=True)
    _unique_code = models.Constraint("UNIQUE(code)", "Sales channel code must be unique.")

    @api.constrains("code")
    def _check_code(self):
        for record in self:
            if not record.code or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", record.code):
                raise ValidationError(self.env._("Use an uppercase stable channel code (letters, digits, underscores)."))

    def write(self, vals):
        if "code" in vals and any(record.code != vals["code"] for record in self):
            raise ValidationError(self.env._("A Sales Channel code is immutable after creation."))
        return super().write(vals)


class ResCompany(models.Model):
    _inherit = "res.company"

    enable_sale_channel_policy = fields.Boolean(
        string="Enforce Sales Channel Product Eligibility", default=False,
        help="Enable only after channel assignments, special flows and roles have been tested.",
    )

    def _check_policy_admin(self):
        if not (self.env.su or self.env.user.has_group("base.group_system")):
            raise AccessError(self.env._("Only an administrator may activate the sales channel policy."))

    @api.model_create_multi
    def create(self, vals_list):
        if any("enable_sale_channel_policy" in vals for vals in vals_list) or self.env.context.get("default_enable_sale_channel_policy"):
            self._check_policy_admin()
        with self.env.cr.savepoint():
            companies = super().create(vals_list)
            if any(company.enable_sale_channel_policy for company in companies):
                self._check_policy_admin()
            return companies

    def write(self, vals):
        if "enable_sale_channel_policy" in vals:
            self._check_policy_admin()
        return super().write(vals)


class ProductTemplate(models.Model):
    _inherit = "product.template"

    allowed_sale_channel_ids = fields.Many2many(
        "sale.channel.policy", "product_template_sale_channel_policy_rel",
        "product_tmpl_id", "channel_id", string="Allowed Sales Channels",
    )

    def _check_channel_editor(self):
        if not (self.env.su or self.env.user.has_group("sales_team.group_sale_manager")):
            raise AccessError(self.env._("Only a Sales Manager may assign product sales channels."))

    @api.model_create_multi
    def create(self, vals_list):
        with self.env.cr.savepoint():
            products = super().create(vals_list)
            if any(p.allowed_sale_channel_ids for p in products):
                self._check_channel_editor()
            return products

    def write(self, vals):
        if "allowed_sale_channel_ids" in vals:
            self._check_channel_editor()
        return super().write(vals)


class SaleOrder(models.Model):
    _inherit = "sale.order"

    eligibility_channel_id = fields.Many2one(
        "sale.channel.policy", string="Sales Channel", ondelete="restrict",
        index=True, copy=True,
    )

    eligibility_enforced = fields.Boolean(related="company_id.enable_sale_channel_policy", readonly=True)

    def _check_channel_lines(self):
        for order in self:
            if order.eligibility_enforced:
                order.order_line._check_channel_eligibility()

    @api.model_create_multi
    def create(self, vals_list):
        with self.env.cr.savepoint():
            orders = super().create(vals_list)
            orders._check_channel_lines()
            return orders

    def write(self, vals):
        if "eligibility_channel_id" in vals:
            for order in self:
                if order.eligibility_enforced and order.state not in ("draft", "sent") and order.eligibility_channel_id.id != vals["eligibility_channel_id"]:
                    raise ValidationError(self.env._("The sales channel cannot be changed after the quotation stage."))
        relevant = {"eligibility_channel_id", "order_line", "company_id"} & vals.keys()
        confirming = vals.get("state") == "sale"
        if not relevant and not confirming:
            return super().write(vals)
        with self.env.cr.savepoint():
            result = super().write(vals)
            self._check_channel_lines()
            return result

    def action_confirm(self):
        self._check_channel_lines()
        return super().action_confirm()

    def _get_product_catalog_domain(self):
        self.ensure_one()
        native = super()._get_product_catalog_domain()
        return native & _channel_domain(self.eligibility_channel_id) if self.eligibility_enforced else native


class SaleOrderLine(models.Model):
    _inherit = "sale.order.line"

    def _check_channel_eligibility(self):
        for line in self:
            if not line.order_id.eligibility_enforced:
                continue
            # Preserve actual section/subsection/note records, not an arbitrary
            # context or automated caller bypass.
            if line.display_type in ("line_section", "line_subsection", "line_note"):
                continue
            channel = line.order_id.eligibility_channel_id
            product = line.product_id
            if not channel or not channel.active:
                raise ValidationError(self.env._("Select an active Sales Channel before adding sales products."))
            if not product:
                raise ValidationError(self.env._("A product is required for this sales line. Manual and special lines require separate policy approval."))
            if not product.active or not product.product_tmpl_id.active or not product.sale_ok or channel not in product.product_tmpl_id.allowed_sale_channel_ids:
                raise ValidationError(self.env._(
                    "Product %(product)s is not eligible for Sales Channel %(channel)s. Correct the product or channel first.",
                    product=product.display_name, channel=channel.display_name,
                ))

    @api.model_create_multi
    def create(self, vals_list):
        with self.env.cr.savepoint():
            lines = super().create(vals_list)
            lines._check_channel_eligibility()
            return lines

    def write(self, vals):
        if not ({"product_id", "product_template_id", "order_id", "display_type", "product_uom_qty", "product_uom_id"} & vals.keys()):
            return super().write(vals)
        with self.env.cr.savepoint():
            result = super().write(vals)
            self._check_channel_eligibility()
            return result
