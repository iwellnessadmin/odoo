"""Review-only adaptation of the frozen, scoped PASS generic Revision02.

Not a released Odoo module. No generic taxonomy, ACL, menu, or duplicate
membership/order/invoice field. Current manual field providers must exist.
Special-line/classification and hook-order acceptance remain mandatory.
"""
from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.fields import Domain

CHANNEL = "x_sales_channel_id"
ALLOWED = "x_studio_allowed_sales_channels_1"


def _channel_domain(channel, variant=False):
    # Current x_sales_channel registry has no active field. Do not invent one.
    if not channel:
        return Domain("id", "=", False)
    field = f"product_tmpl_id.{ALLOWED}" if variant else ALLOWED
    return Domain(field, "in", channel.ids)


class ResCompany(models.Model):
    _inherit = "res.company"

    iw_sale_channel_eligibility_enabled = fields.Boolean(
        string="Enforce iWellness Sales Channel Product Eligibility",
        default=False,
        help="Keep OFF until exact Staging provider and scoped UAT admission.",
    )

    def _iw_check_policy_admin(self):
        if not (self.env.su or self.env.user.has_group("base.group_system")):
            raise AccessError(self.env._("Only an administrator may activate the sales channel policy."))

    @api.model_create_multi
    def create(self, vals_list):
        key = "iw_sale_channel_eligibility_enabled"
        if any(key in vals for vals in vals_list) or self.env.context.get("default_" + key):
            self._iw_check_policy_admin()
        with self.env.cr.savepoint():
            records = super().create(vals_list)
            if any(record.iw_sale_channel_eligibility_enabled for record in records):
                self._iw_check_policy_admin()
            return records

    def write(self, vals):
        if "iw_sale_channel_eligibility_enabled" in vals:
            self._iw_check_policy_admin()
        return super().write(vals)


class SaleOrder(models.Model):
    _inherit = "sale.order"

    iw_sale_channel_eligibility_enabled = fields.Boolean(
        related="company_id.iw_sale_channel_eligibility_enabled", readonly=True,
    )

    def _iw_check_channel_lines(self):
        for order in self:
            if order.iw_sale_channel_eligibility_enabled:
                order.order_line._iw_check_channel_eligibility()

    @api.model_create_multi
    def create(self, vals_list):
        with self.env.cr.savepoint():
            orders = super().create(vals_list)
            orders._iw_check_channel_lines()
            return orders

    def write(self, vals):
        if CHANNEL in vals:
            for order in self:
                if (order.iw_sale_channel_eligibility_enabled
                        and order.state not in ("draft", "sent")
                        and (order[CHANNEL].id or False) != vals[CHANNEL]):
                    raise ValidationError(self.env._(
                        "The sales channel cannot be changed after the quotation stage."
                    ))
        relevant = {CHANNEL, "order_line", "company_id"} & vals.keys()
        confirming = vals.get("state") == "sale"
        if not relevant and not confirming:
            return super().write(vals)
        # Preserve unchanged historical lines on confirmed sales orders.
        # This is NOT grandfathering a newly added or modified ineligible SKU.
        # Snapshot actual line inputs, not client-supplied command metadata:
        # relational LINK/SET may assign the inverse after a nested write.
        # Never use a bypass context or persistent legacy allow-list.
        historical = {}
        if ("order_line" in vals and not confirming
                and not ({CHANNEL, "company_id"} & vals.keys())):
            for order in self:
                if order.state == "sale" and order.iw_sale_channel_eligibility_enabled:
                    historical[order.id] = (
                        (order.state, order.company_id.id, order[CHANNEL].id,
                         order.iw_sale_channel_eligibility_enabled),
                        {line.id: line._iw_channel_input_signature()
                         for line in order.order_line},
                    )
        with self.env.cr.savepoint():
            result = super().write(vals)
            for order in self:
                before = historical.get(order.id)
                if before is None or before[0] != (
                        order.state, order.company_id.id, order[CHANNEL].id,
                        order.iw_sale_channel_eligibility_enabled):
                    # Draft/sent, explicit channel/company and confirmation,
                    # and any changed order scope retain the full guard.
                    order._iw_check_channel_lines()
                else:
                    # New/relinked or effectively changed rows must pass even
                    # if a relational operation bypassed the child hook.
                    # Unchanged old lines do not block unrelated changes.
                    order.order_line.filtered(lambda line:
                        before[1].get(line.id) != line._iw_channel_input_signature()
                    )._iw_check_channel_eligibility()
            return result

    def action_confirm(self):
        self._iw_check_channel_lines()
        return super().action_confirm()

    def _get_product_catalog_domain(self):
        self.ensure_one()
        native = super()._get_product_catalog_domain()
        if not self.iw_sale_channel_eligibility_enabled:
            return native
        # Core Catalog actually searches product.product; use explicit template link.
        return native & _channel_domain(self[CHANNEL], variant=True)


class SaleOrderLine(models.Model):
    _inherit = "sale.order.line"

    def _iw_is_native_special_line(self):
        """Review-only, source-backed structural eligibility exemptions.

        Exact Stage Core 0cbc9486. This does NOT authenticate a reward or
        replace loyalty's own authorization or business controls. Do not
        enable until native intermediate states and runtime ACLs are tested.
        """
        self.ensure_one()
        product = self.product_id

        # Core non-accountable lines have no product and zero price/quantity.
        if self.display_type in ("line_section", "line_subsection", "line_note"):
            return (
                not product
                and not self.product_template_id
                and self.product_uom_qty == 0.0
                and self.price_unit == 0.0
            )
        # Core native nondisplay DP generation: no product and zero ordered qty.
        if self._is_downpayment():
            return (
                not product
                and not self.product_template_id
                and self.product_uom_qty == 0.0
            )

        # A physical product (including a free reward or a combo component)
        # is an ordinary channel-controlled SKU, never a technical exemption.
        # The installed target has no delivery module; no generic delivery
        # exception. A future delivery-provider change requires review.
        if not product or product.type != "service":
            return False

        # Only non-positive, non-negative-quantity technical discount lines
        # are considered. Native negative/refund edge cases remain UAT HOLD.
        if self.price_unit > 0.0 or self.product_uom_qty < 0.0:
            return False

        # sale_loyalty _is_discount_line() accepts a discount reward flag;
        # do NOT use that broad predicate. Match the actual dedicated service
        # product, reward/card program relationship and native identifier.
        # Never grant an exception to the physical reward product itself.
        if self.reward_id:
            reward = self.reward_id
            coupon = self.coupon_id
            return bool(
                self.is_reward_line
                and reward.reward_type == "discount"
                and coupon
                and reward.program_id
                and coupon.program_id == reward.program_id
                and (not reward.company_id or reward.company_id == self.company_id)
                and self.reward_identifier_code
                and product == reward.discount_line_product_id
                and not product.sale_ok
            )

        if self.coupon_id:
            return False

        # Native _reset_loyalty(complete=True) clears reward/coupon but retains
        # the identifier and dedicated service product until replacement/unlink.
        # Allow only the exact zero-value, non-sellable technical cleanup shape
        # and require a currently readable same-company/global discount mapping.
        # This is a structural SKU exception, NOT proof of who generated a row.
        if self.reward_identifier_code:
            if (
                product.sale_ok
                or self.price_unit != 0.0
                or self.technical_price_unit != 0.0
                or self.points_cost != 0.0
            ):
                return False
            return bool(self.env["loyalty.reward"].with_context(
                active_test=False
            ).search([
                ("reward_type", "=", "discount"),
                ("discount_line_product_id", "=", product.id),
                ("company_id", "in", [False, self.company_id.id]),
            ], limit=1))

        # Global-discount wizard uses this company's configured service product.
        return bool(product == self.company_id.sale_discount_product_id)

    def _iw_channel_input_signature(self):
        """Compare actual eligibility inputs of existing confirmed-order rows.

        Read-only snapshot; no user-controlled bypass and no persisted state.
        Ordinary price/description-only changes are deliberately excluded.
        Technical service money/points are included where classification uses
        them. A changed ordered quantity/UOM/identity still needs validation.
        """
        self.ensure_one()
        product = self.product_id
        technical = bool(
            product and product.type == "service"
            and (self.reward_id or self.coupon_id or self.reward_identifier_code
                 or product == self.company_id.sale_discount_product_id)
        )
        monetary = (self.price_unit, self.technical_price_unit, self.points_cost) if technical else None
        order = self.order_id
        return (
            order.id, order.state, order[CHANNEL].id,
            order.iw_sale_channel_eligibility_enabled,
            self.company_id.id, product.id,
            self.product_template_id.id, self.display_type,
            self.product_uom_qty, self.product_uom_id.id,
            self.is_downpayment, self.reward_id.id, self.coupon_id.id,
            self.reward_identifier_code, self.combo_item_id.id,
            self.linked_line_id.id, monetary,
        )

    def _iw_check_channel_eligibility(self):
        for line in self:
            order = line.order_id
            if not order.iw_sale_channel_eligibility_enabled:
                continue
            if line._iw_is_native_special_line():
                continue
            channel = order[CHANNEL]
            product = line.product_id
            if not channel:
                raise ValidationError(self.env._(
                    "Select a Sales Channel before adding sales products."
                ))
            if not product:
                raise ValidationError(self.env._(
                    "A product is required for this sales line."
                ))
            if (not product.active or not product.product_tmpl_id.active
                    or not product.sale_ok or channel not in product.product_tmpl_id[ALLOWED]):
                raise ValidationError(self.env._(
                    "Product %(product)s is not eligible for Sales Channel %(channel)s. Correct the product or channel first.",
                    product=product.display_name, channel=channel.display_name,
                ))

    @api.model_create_multi
    def create(self, vals_list):
        with self.env.cr.savepoint():
            lines = super().create(vals_list)
            lines._iw_check_channel_eligibility()
            return lines

    def write(self, vals):
        relevant = {"product_id", "product_template_id", "order_id", "display_type",
                    "product_uom_qty", "product_uom_id", "is_downpayment", "reward_id",
                    "coupon_id", "reward_identifier_code",
                    "combo_item_id", "linked_line_id"}
        checked_lines = self
        if not (relevant & vals.keys()):
            # Recheck monetary/cleanup shape only for possible technical service
            # rows; ordinary repricing must not revalidate old historical SKUs.
            if not ({"price_unit", "technical_price_unit", "points_cost"} & vals.keys()):
                return super().write(vals)
            checked_lines = self.filtered(lambda line:
                line.order_id.iw_sale_channel_eligibility_enabled
                and line.product_id
                and line.product_id.type == "service"
                and (
                    line.reward_id
                    or line.coupon_id
                    or line.reward_identifier_code
                    or line.product_id == line.company_id.sale_discount_product_id
                )
            )
            if not checked_lines:
                return super().write(vals)
        # A no-op write to a previously confirmed old row is not a new
        # product selection. Still check every new/draft row and any changed
        # eligibility input, including quantity and technical money shape.
        historical = {
            line.id: line._iw_channel_input_signature()
            for line in checked_lines
            if (line.order_id.state == "sale"
                and line.order_id.iw_sale_channel_eligibility_enabled)
        }
        with self.env.cr.savepoint():
            result = super().write(vals)
            checked_lines.filtered(lambda line:
                line.id not in historical
                or historical[line.id] != line._iw_channel_input_signature()
            )._iw_check_channel_eligibility()
            return result
