from odoo import api, Command, fields, models
from odoo.addons.sale.models.sale_order import SaleOrder as NativeSaleOrder
from odoo.exceptions import AccessError, UserError
from odoo.tools import float_compare


_ORDER_FLOW = object()
_POST_FLOW = object()
_PROCUREMENT = object()
_SYNC_FIELDS = {
    "order_line", "partner_id", "partner_invoice_id", "partner_shipping_id", "currency_id",
    "fiscal_position_id", "payment_term_id", "pricelist_id", "note", "client_order_ref",
    "commitment_date", "x_delivery_method", "x_planned_payment_method",
    "x_studio_delivery_date", "x_studio_delivery_period", "x_sales_channel_id", "warehouse_id",
    "team_id", "preferred_payment_method_line_id", "company_id",
}
_INVOICE_FIELDS = {
    "partner_id", "partner_shipping_id", "currency_id", "fiscal_position_id",
    "invoice_payment_term_id", "invoice_line_ids", "line_ids", "invoice_origin",
    "company_id", "journal_id", "ref", "narration", "preferred_payment_method_line_id",
    "x_sales_channel_id", "x_iw_delivery_address_id", "delivery_date", "invoice_date",
    "invoice_date_due", "payment_reference", "invoice_user_id", "team_id", "move_type",
    "date", "auto_post",
}
_SALE_LINE_FIELDS = {
    "order_id", "product_id", "product_uom_id", "name", "sequence", "product_uom_qty",
    "price_unit", "discount", "tax_ids", "display_type", "analytic_distribution",
}
_INVOICE_LINE_FIELDS = {
    "move_id", "sale_line_ids", "product_id", "product_uom_id", "name", "sequence",
    "quantity", "price_unit", "discount", "tax_ids", "display_type", "account_id",
    "currency_id", "analytic_distribution",
}
_LINE_TYPES = {"product", "line_section", "line_subsection", "line_note"}
_MANAGED_FIELD = "iw_posted_delivery_order"
_SOURCE_FIELD = "iw_managed_sale_order_id"


def _is_order_flow(env):
    return env.context.get("iw_order_flow") is _ORDER_FLOW


def _is_invoice_flow(env):
    return _is_order_flow(env) or env.context.get("iw_order_flow") is _POST_FLOW


class SaleOrder(models.Model):
    _inherit = "sale.order"

    iw_posted_delivery_order = fields.Boolean(readonly=True, copy=False, index=True)
    iw_can_amend_confirmed_pricelist = fields.Boolean(compute="_compute_iw_can_amend_confirmed_pricelist")

    @api.depends("iw_posted_delivery_order", "locked", "state", "invoice_ids.state", "iw_attribution_revision")
    @api.depends_context("uid", "company")
    def _compute_iw_can_amend_confirmed_pricelist(self):
        for order in self:
            order.iw_can_amend_confirmed_pricelist = bool(
                order.iw_posted_delivery_order and order.state == "sale" and not order.locked
                and order.has_access("write")
                and not order._iw_invoices_for_lock().filtered(
                    lambda move: move.state == "posted" or move._iw_attribution_snapshot().lock_active
                )
            )

    def _iw_is_dispatch_channel(self):
        self.ensure_one()
        config = self.env["ir.config_parameter"].sudo()
        company = config.get_str("iw_posted_delivery.company_id")
        channel = config.get_str("iw_posted_delivery.channel_id")
        pilot = config.get_str("iw_posted_delivery.pilot_order_id") or ""
        pilot_ids = {order_id.strip() for order_id in pilot.split(",")}
        return (
            bool(company and channel and self._fields.get("x_sales_channel_id"))
            and str(self.company_id.id) == company and str(self.x_sales_channel_id.id) == channel
            and str(self.id) in pilot_ids
        )

    @api.model_create_multi
    def create(self, vals_list):
        if self.env.context.get("default_" + _MANAGED_FIELD) or any(
            _MANAGED_FIELD in vals for vals in vals_list
        ):
            raise AccessError(self.env._("The invoice-controlled delivery flag is managed by Odoo."))
        return super().create(vals_list)

    def _action_confirm(self):
        new_flow = self.filtered(lambda order: order._iw_is_dispatch_channel())
        for order in new_flow:
            order._iw_standard_lines()
        if new_flow:
            new_flow.with_context(iw_order_flow=_ORDER_FLOW).write({_MANAGED_FIELD: True})
        return super()._action_confirm()

    def _should_be_locked(self):
        return not self.iw_posted_delivery_order and super()._should_be_locked()

    def _iw_standard_lines(self):
        self.ensure_one()
        lines = self.order_line
        if any(
            line.is_downpayment or line.product_id.type == "combo"
            or (not line.display_type and line.product_id.invoice_policy != "order")
            for line in lines
        ):
            raise UserError(self.env._("Invoice-controlled Standard Orders require regular lines invoiced by ordered quantity."))
        return lines.filtered(lambda line: not line.display_type)

    def _iw_reserve_posted_delivery(self):
        self.ensure_one()
        lines = self.order_line.filtered(lambda line: line.product_id.type == "consu")
        if not lines:
            return
        lines.with_context(iw_posted_procurement=_PROCUREMENT)._action_launch_stock_rule()
        transfers = self.picking_ids.filtered(lambda picking: picking.state not in ("cancel", "done"))
        if transfers:
            transfers.action_assign()
        outbound = transfers.move_ids.filtered(lambda move: move.location_dest_id.usage == "customer")
        if (
            not transfers or any(picking.state != "assigned" for picking in transfers)
            or set(lines.ids) != set(outbound.sale_line_id.ids)
            or any(move.state != "assigned" for move in transfers.move_ids if move.state != "cancel")
        ):
            raise UserError(self.env._("There is not enough available stock to post this Standard Order."))

    def _prepare_invoice(self):
        vals = super()._prepare_invoice()
        if self.iw_posted_delivery_order and _is_order_flow(self.env):
            vals[_SOURCE_FIELD] = self.id
            if "x_studio_delivery_date" in self._fields:
                vals["delivery_date"] = self.x_studio_delivery_date
        return vals

    def _iw_invoices_for_lock(self):
        self.ensure_one()
        invoices = super()._iw_invoices_for_lock()
        if self.iw_posted_delivery_order:
            invoices |= self.env["account.move"].sudo().search([
                (_SOURCE_FIELD, "=", self.id),
                ("company_id", "=", self.company_id.id),
                ("move_type", "=", "out_invoice"),
            ])
        return invoices

    def _iw_open_standard_draft(self):
        self.ensure_one()
        if self.locked:
            raise UserError(self.env._("This Sales Order is locked. Use the invoice amendment process."))
        invoices = self._iw_invoices_for_lock().filtered(lambda move: move.state != "cancel")
        if len(invoices) != 1 or invoices.state != "draft":
            if invoices:
                raise UserError(self.env._("Use the invoice amendment process for this linked invoice."))
            return invoices
        if invoices.iw_managed_sale_order_id.id != self.id:
            raise UserError(self.env._("The draft must be linked to this Sales Order only."))
        return invoices

    def write(self, vals):
        if _MANAGED_FIELD in vals and not _is_order_flow(self.env):
            raise AccessError(self.env._("The invoice-controlled delivery flag is managed by Odoo."))
        if not _SYNC_FIELDS.intersection(vals):
            return super().write(vals)
        managed = self.filtered(_MANAGED_FIELD)
        if not managed:
            return super().write(vals)
        managed.check_access("write")
        managed._iw_lock_attribution()
        if {"company_id", "x_sales_channel_id"}.intersection(vals) and any(
            vals.get("company_id", order.company_id.id) != order.company_id.id
            or vals.get("x_sales_channel_id", order.x_sales_channel_id.id) != order.x_sales_channel_id.id
            for order in managed
        ):
            raise UserError(self.env._("The company and sales channel must stay consistent with the invoice flow."))
        drafts = [(order, order._iw_open_standard_draft()) for order in managed]
        original_links = [
            {line.id: line.sale_line_ids.id for line in draft.invoice_line_ids if len(line.sale_line_ids) == 1}
            for order, draft in drafts
        ]
        scoped = self.with_context(iw_order_flow=_ORDER_FLOW)
        amend = scoped.browse()
        if "pricelist_id" in vals:
            amend = scoped.filtered(lambda order: order.iw_posted_delivery_order and order.state == "sale")
        ordinary = scoped - amend
        result = super(SaleOrder, ordinary).write(vals) if ordinary else True
        if amend:
            pricelist_id = vals["pricelist_id"]
            changed = amend.filtered(lambda order: order.pricelist_id.id != pricelist_id)
            if changed:
                pricelist = self.env["product.pricelist"].browse(pricelist_id).exists()
                if pricelist:
                    pricelist.check_access("read")
                if pricelist_id and (not pricelist or not pricelist.active):
                    raise UserError(self.env._("Select an active pricelist for this Sales Order."))
                # Only the pricelist field skips the native confirmed-order guard. ORM access,
                # company validation, tracking and currency recomputation still run.
                super(NativeSaleOrder, changed).write({"pricelist_id": pricelist_id})
            remaining = {field: value for field, value in vals.items() if field != "pricelist_id"}
            if remaining:
                result = super(SaleOrder, amend).write(remaining) and result
            for order in changed:
                order._iw_reprice_unposted_order()
        for (order, draft), links in zip(drafts, original_links):
            if draft:
                order._iw_sync_existing_draft(draft, links)
        return result

    def _iw_reprice_unposted_order(self):
        self.ensure_one()
        self._recompute_prices()
        # Odoo counts draft invoice lines in qty_invoiced. Refresh just those lines
        # with the standard price helper after the order-level draft check has passed.
        lines = self._get_update_prices_lines().filtered(
            lambda line: line.qty_invoiced > 0 and line.product_id and line.product_uom_id
            and not line.is_downpayment and not line._is_global_discount()
            and not (line.product_id.reinvoice_policy == "cost" and line.is_expense)
        )
        for line in lines.with_context(sale_write_from_compute=True):
            line._reset_price_unit()

    def _iw_sync_existing_draft(self, draft, original_links=None):
        self.ensure_one()
        draft.ensure_one()
        if draft.state != "draft" or draft.company_id != self.company_id:
            raise UserError(self.env._("Only an unposted invoice of this company can be synchronized."))
        self._iw_standard_lines()
        order = self.with_company(self.company_id).with_context(lang=self.partner_invoice_id.lang)
        order_lines = order.order_line
        previous = {}
        for line in draft.invoice_line_ids:
            source = line.sale_line_ids
            source_id = source.id if len(source) == 1 else (original_links or {}).get(line.id)
            if not source_id or len(source) > 1 or source_id in previous:
                raise UserError(self.env._("This draft contains lines that cannot be safely synchronized from the order."))
            previous[source_id] = line.id
        commands = []
        for seq, line in enumerate(order_lines, 1):
            quantities = {} if line.display_type else {"quantity": line.product_uom_qty}
            values = line._prepare_invoice_line(sequence=seq, **quantities)
            line._set_analytic_distribution(values)
            current = previous.pop(line.id, None)
            if current:
                values.pop("sale_line_ids", None)
                commands.append(Command.update(current, values))
            else:
                commands.append(Command.create(values))
        commands.extend(Command.delete(line_id) for line_id in previous.values())
        header = order.with_context(iw_order_flow=_ORDER_FLOW)._prepare_invoice()
        vals = {name: header[name] for name in _INVOICE_FIELDS if name in header and name not in {
            "invoice_line_ids", "line_ids", "company_id", "journal_id",
        }}
        vals["invoice_line_ids"] = commands
        # The sole, same-company draft has been identified from its existing SO line links.
        draft.with_context(iw_order_flow=_ORDER_FLOW).write(vals)

    def _create_invoices(self, final=False, grouped=False):
        managed = self.filtered(_MANAGED_FIELD)
        if not managed:
            return super()._create_invoices(final=final, grouped=grouped)
        invoices = self.env["account.move"]
        regular = self - managed
        if regular:
            invoices |= super(SaleOrder, regular)._create_invoices(final=final, grouped=grouped)
        for order in managed:
            order.check_access("write")
            order._iw_lock_attribution()
            draft = order._iw_open_standard_draft()
            if draft:
                draft.with_user(self.env.user).check_access("read")
                invoices |= draft.with_env(self.env)
            else:
                scoped = order.with_context(iw_order_flow=_ORDER_FLOW)
                invoices |= super(SaleOrder, scoped)._create_invoices(final=final, grouped=True)
        return invoices


class SaleOrderLine(models.Model):
    _inherit = "sale.order.line"

    def _iw_require_order_write(self, orders):
        if not _is_order_flow(self.env) and orders.sudo().filtered(_MANAGED_FIELD):
            raise UserError(self.env._("Save the Sales Order to update its invoice and order lines together."))

    @api.model_create_multi
    def create(self, vals_list):
        order_ids = {vals.get("order_id", self.env.context.get("default_order_id")) for vals in vals_list}
        self._iw_require_order_write(self.env["sale.order"].browse(order_ids - {None, False}))
        return super().create(vals_list)

    def write(self, vals):
        if _SALE_LINE_FIELDS.intersection(vals):
            orders = self.order_id | self.env["sale.order"].browse(vals.get("order_id") or [])
            self._iw_require_order_write(orders)
        return super().write(vals)

    def unlink(self):
        self._iw_require_order_write(self.order_id)
        return super().unlink()

    def _action_launch_stock_rule(self, *, previous_product_uom_qty=False):
        lines = self if self.env.context.get("iw_posted_procurement") is _PROCUREMENT else self.filtered(
            lambda line: not line.order_id.iw_posted_delivery_order
        )
        return super(SaleOrderLine, lines)._action_launch_stock_rule(
            previous_product_uom_qty=previous_product_uom_qty,
        )


class AccountMove(models.Model):
    _inherit = "account.move"

    iw_managed_sale_order_id = fields.Many2one(
        "sale.order", readonly=True, copy=False, ondelete="restrict", check_company=True,
        index="btree_not_null", groups="base.group_system",
    )
    iw_managed_order_invoice = fields.Boolean(compute="_compute_iw_managed_order_invoice")
    iw_can_sales_post = fields.Boolean(compute="_compute_iw_can_sales_post")

    @api.depends("move_type", "iw_managed_sale_order_id", "invoice_line_ids.sale_line_ids.order_id.iw_posted_delivery_order")
    def _compute_iw_managed_order_invoice(self):
        for move in self:
            stored = move.sudo()
            move.iw_managed_order_invoice = move.move_type == "out_invoice" and any(
                (stored.iw_managed_sale_order_id | stored.invoice_line_ids.sale_line_ids.order_id).mapped(_MANAGED_FIELD)
            )

    @api.depends("state", "iw_managed_order_invoice")
    @api.depends_context("uid", "company")
    def _compute_iw_can_sales_post(self):
        for move in self:
            move.iw_can_sales_post = bool(
                move.state == "draft" and move.iw_managed_order_invoice and not move.has_access("write")
                and move._iw_sales_post_order()
            )

    def _iw_sales_post_order(self):
        self.ensure_one()
        if (
            not self.env.user.has_group("sales_team.group_sale_salesman")
            or not self.has_access("read") or self.move_type != "out_invoice"
            or self.company_id != self.env.company or self.state != "draft"
        ):
            return self.env["sale.order"]
        order = self.sudo().iw_managed_sale_order_id.with_env(self.env)
        if order and order.has_access("write") and order.iw_posted_delivery_order:
            return order
        return self.env["sale.order"]

    def action_iw_sales_post(self):
        self.ensure_one()
        if not self._iw_sales_post_order():
            raise AccessError(self.env._("You cannot post this Sales Order’s invoice."))
        # Use the normal posting workflow only for the linked invoice in the acting user's company.
        return self.with_context(allowed_company_ids=[self.company_id.id]).sudo().action_post()

    def _iw_validate_standard_invoice(self):
        self.ensure_one()
        move = self.sudo()
        orders, complete = self._iw_source_orders()
        if not complete or len(orders) != 1 or orders != move.iw_managed_sale_order_id:
            raise UserError(self.env._("Post each invoice-controlled order on its own regular invoice."))
        orders._iw_lock_attribution()
        if orders.state != "sale" or orders.locked:
            raise UserError(self.env._("The linked Sales Order must be confirmed and open."))
        if orders._iw_invoices_for_lock().filtered(lambda other: other.id != self.id and other.state != "cancel"):
            raise UserError(self.env._("This order already has another active invoice."))
        lines = move.invoice_line_ids.filtered(lambda line: line.display_type == "product")
        sale_lines = orders._iw_standard_lines()
        price_digits = self.env["decimal.precision"].precision_get("Product Price")
        if len(lines) != len(sale_lines) or any(
            len(line.sale_line_ids) != 1 or line.sale_line_ids not in sale_lines
            or line.product_id != line.sale_line_ids.product_id
            or line.product_uom_id != line.sale_line_ids.product_uom_id
            or line.product_uom_id.compare(line.quantity, line.sale_line_ids.product_uom_qty)
            or float_compare(line.price_unit, line.sale_line_ids.price_unit, precision_digits=price_digits)
            or line.discount != line.sale_line_ids.discount
            or line.tax_ids != line.sale_line_ids.tax_ids
            for line in lines
        ) or len(lines.sale_line_ids) != len(sale_lines):
            raise UserError(self.env._("The products, quantities, prices, discounts and taxes must match the Sales Order."))
        if (
            move.partner_id != orders.partner_invoice_id or move.partner_shipping_id != orders.partner_shipping_id
            or move.currency_id != orders.currency_id or move.invoice_payment_term_id != orders.payment_term_id
        ):
            raise UserError(self.env._("The invoice customer, addresses, currency and payment terms must match the Sales Order."))
        return orders

    @api.model_create_multi
    def create(self, vals_list):
        if not _is_order_flow(self.env) and (
            self.env.context.get("default_" + _SOURCE_FIELD) or any(_SOURCE_FIELD in vals for vals in vals_list)
        ):
            raise AccessError(self.env._("Create this invoice from its Sales Order."))
        return super().create(vals_list)

    def write(self, vals):
        if not _is_invoice_flow(self.env):
            if _SOURCE_FIELD in vals:
                raise AccessError(self.env._("The source Sales Order is managed by Odoo."))
            if _INVOICE_FIELDS.intersection(vals) and any(
                move.state == "draft" and move.iw_managed_order_invoice for move in self
            ):
                raise UserError(self.env._("Edit the Sales Order to update this draft invoice."))
            if vals.get("state") in ("posted", "draft") and any(
                move.state != vals["state"] and move.iw_managed_order_invoice for move in self
            ):
                raise UserError(self.env._("Use the invoice posting or amendment process."))
        return super().write(vals)

    def _iw_draft_source_for_creator(self):
        self.ensure_one()
        if self.iw_managed_order_invoice:
            raise UserError(self.env._("Edit the Sales Order to change the Order Creator."))
        return super()._iw_draft_source_for_creator()

    def _post(self, soft=True):
        governed = self.filtered(lambda move: move.state == "draft" and move.iw_managed_order_invoice)
        if not governed:
            return super()._post(soft=soft)
        self.check_access("write")
        with self.env.cr.savepoint():
            source_orders = {move.id: move._iw_validate_standard_invoice() for move in governed}
            result = super(AccountMove, self.with_context(iw_order_flow=_POST_FLOW))._post(soft=soft)
            for invoice in governed.filtered(lambda move: move.state == "posted"):
                order = source_orders[invoice.id]
                order._iw_reserve_posted_delivery()
                order.action_lock()
        return result

    def _iw_dispatch_is_paid_or_approved(self, order):
        self.ensure_one()
        config = self.env["ir.config_parameter"].sudo()
        method = order["x_planned_payment_method"] if "x_planned_payment_method" in order._fields else False
        if method and method == config.get_str("iw_posted_delivery.cod_key"):
            return True
        approved = self.commercial_partner_id.with_company(order.company_id).property_payment_term_id
        if (
            approved and self.invoice_payment_term_id == approved
            and self.invoice_date_due and self.invoice_date and self.invoice_date_due > self.invoice_date
        ):
            return True
        if self.payment_state not in ("in_payment", "paid"):
            return False
        partials, _exchange_moves = self._get_reconciled_invoices_partials()
        received = 0.0
        for _partial, amount, counterpart in partials:
            payment = counterpart.move_id.origin_payment_id
            if not (
                payment and payment.payment_type == "inbound" and payment.company_id == self.company_id
                and payment.commercial_partner_id == self.commercial_partner_id
                and counterpart.move_id.state == "posted"
                and payment.state in ("in_process", "paid", "reconciled")
            ):
                continue
            liquidity, receivable, write_off = payment._seek_for_lines()
            if liquidity and counterpart in receivable and not write_off:
                received += amount
        return self.currency_id.compare_amounts(received, self.amount_total) >= 0


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    def _iw_require_invoice_flow(self, moves):
        if not _is_invoice_flow(self.env) and any(
            move.state == "draft" and move.iw_managed_order_invoice for move in moves.sudo()
        ):
            raise UserError(self.env._("Edit the Sales Order to update this draft invoice."))

    @api.model_create_multi
    def create(self, vals_list):
        move_ids = {
            vals.get("move_id", self.env.context.get("default_move_id"))
            for vals in vals_list
            if vals.get("display_type", self.env.context.get("default_display_type", "product")) in _LINE_TYPES
        }
        self._iw_require_invoice_flow(self.env["account.move"].browse(move_ids - {None, False}))
        return super().create(vals_list)

    def write(self, vals):
        if _INVOICE_LINE_FIELDS.intersection(vals):
            lines = self if vals.get("display_type") in _LINE_TYPES else self.filtered(
                lambda line: line.display_type in _LINE_TYPES
            )
            moves = lines.move_id | self.env["account.move"].browse(vals.get("move_id") or [])
            self._iw_require_invoice_flow(moves)
        return super().write(vals)

    def unlink(self):
        self._iw_require_invoice_flow(self.filtered(lambda line: line.display_type in _LINE_TYPES).move_id)
        return super().unlink()


class StockMove(models.Model):
    _inherit = "stock.move"

    def _iw_dispatch_orders(self):
        outbound = self.filtered(lambda move: move.location_dest_id.usage == "customer")
        tracked = outbound.sudo()
        return (tracked.sale_line_id.order_id | tracked.picking_id.sale_id).filtered(_MANAGED_FIELD)

    def _iw_check_dispatch_release(self, orders):
        orders._iw_lock_attribution()
        for order in orders:
            posted = order._iw_invoices_for_lock().filtered(
                lambda move: move.state == "posted" and move.iw_managed_sale_order_id == order
            )
            if len(posted) != 1 or not posted._iw_dispatch_is_paid_or_approved(order):
                raise UserError(self.env._("Dispatch is on hold until invoicing and the payment or approved credit conditions are met."))
            delivery_date = order["x_studio_delivery_date"] if "x_studio_delivery_date" in order._fields else order.commitment_date
            has_period = "x_studio_delivery_period" not in order._fields or order["x_studio_delivery_period"]
            if not delivery_date or not has_period:
                raise UserError(self.env._("Set the delivery date and period before dispatching this order."))

    def _action_done(self, cancel_backorder=False):
        self._iw_check_dispatch_release(self._iw_dispatch_orders())
        return super()._action_done(cancel_backorder=cancel_backorder)


class StockPicking(models.Model):
    _inherit = "stock.picking"

    def button_validate(self):
        pending = self.filtered(lambda picking: picking.state not in ("done", "cancel"))
        moves = pending.sudo().move_ids.filtered(lambda move: move.state not in ("done", "cancel"))
        governed = moves._iw_dispatch_orders()
        if governed:
            pending.check_access("write")
            # Show the release hold before optional stock confirmation wizards. The
            # stock move checks again at completion, including other entry points.
            moves._iw_check_dispatch_release(governed)
        return super().button_validate()
