# Explicit base product UoM governance; no exception token or import bypass.
from odoo import api, fields, models, _, SUPERUSER_ID
from odoo.exceptions import AccessError, UserError, ValidationError

_GROUP = "iw_cfg_c34_uom_guard.group_product_master_uom"
_HISTORY = ("sale.order.line", "purchase.order.line", "stock.move", "stock.move.line", "account.move.line", "pos.order.line")

class ProductTemplate(models.Model):
    _inherit = "product.template"

    iw_can_change_base_uom = fields.Boolean(compute="_compute_iw_can_change_base_uom")

    @api.model
    def _iw_has_uom_role(self):
        # uid=1 is only the trusted maintenance/registry account; sudo() by a
        # normal user does not turn that user into Product Master Administrator.
        return self.env.uid == SUPERUSER_ID or self.env.user.has_group(_GROUP)

    def _iw_used_base_uom(self):
        self.ensure_one()
        product_ids = self.sudo().with_context(active_test=False).product_variant_ids.ids
        if not product_ids:
            return False
        for model_name in _HISTORY:
            if model_name in self.env and self.env[model_name].sudo().with_context(active_test=False).search_count(
                    [("product_id", "in", product_ids)], limit=1):
                return True
        return bool(self.env["stock.quant"].sudo().with_context(active_test=False).search_count(
            [("product_id", "in", product_ids), "|", ("quantity", "!=", 0), ("reserved_quantity", "!=", 0)],
            limit=1))

    @api.depends("uom_id")
    @api.depends_context("uid")
    def _compute_iw_can_change_base_uom(self):
        allowed = self._iw_has_uom_role()
        for product in self:
            product.iw_can_change_base_uom = bool(allowed and (not product._origin.id or not product._origin._iw_used_base_uom()))

    def _iw_check_base_uom_change(self, value):
        changed = self.filtered(lambda p: p.uom_id.id != value)
        if not changed:
            return
        changed.check_access("write")
        if not self._iw_has_uom_role():
            raise AccessError(_("Only the iWellness Product Master Administrator may change the base unit of measure."))
        # All companies and archived variants count. Error contains no transaction details.
        if any(product._iw_used_base_uom() for product in changed):
            raise UserError(_("This product has transaction or stock history. Do not change its base unit of measure directly. Request an approved Finance / Inventory review and a new product code if required."))

    @api.model_create_multi
    def create(self, vals_list):
        if any("uom_id" in vals for vals in vals_list) and not self._iw_has_uom_role():
            raise AccessError(_("Only the iWellness Product Master Administrator may explicitly set the base unit of measure."))
        return super().create(vals_list)

    def write(self, vals):
        if "uom_id" in vals:
            self._iw_check_base_uom_change(vals["uom_id"])
        return super().write(vals)

class ProductProduct(models.Model):
    _inherit = "product.product"

    @api.model_create_multi
    def create(self, vals_list):
        T = self.env["product.template"]
        for vals in vals_list:
            if "uom_id" not in vals:
                continue
            if vals.get("product_tmpl_id"):
                T.browse(vals["product_tmpl_id"])._iw_check_base_uom_change(vals["uom_id"])
            elif not T._iw_has_uom_role():
                raise AccessError(_("Only the iWellness Product Master Administrator may explicitly set the base unit of measure."))
        return super().create(vals_list)

    def write(self, vals):
        if "uom_id" in vals:
            self.check_access("write")
            self.product_tmpl_id._iw_check_base_uom_change(vals["uom_id"])
        return super().write(vals)


class SaleOrderLineUomGovernance(models.Model):
    _inherit = "sale.order.line"

    @api.constrains("product_id", "product_uom_id")
    def _iw_validate_line_uom(self):
        lines = self.filtered(lambda line: not line.display_type and line.product_id and line.product_uom_id)
        lines._compute_allowed_uom_ids()
        for line in lines:
            if line.product_uom_id not in line.allowed_uom_ids:
                raise ValidationError(_("Select a unit of measure available for this product."))


class PurchaseOrderLineUomGovernance(models.Model):
    _inherit = "purchase.order.line"

    @api.constrains("product_id", "uom_id")
    def _iw_validate_line_uom(self):
        lines = self.filtered(lambda line: not line.display_type and line.product_id and line.uom_id)
        lines._compute_allowed_uom_ids()
        for line in lines:
            if line.uom_id not in line.allowed_uom_ids:
                raise ValidationError(_("Select a unit of measure available for this product or its applicable suppliers."))
