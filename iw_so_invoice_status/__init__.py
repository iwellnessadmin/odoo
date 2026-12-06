from odoo import api, fields, models
from odoo.exceptions import AccessError, MissingError
from odoo.tools.float_utils import float_compare

STATUS_FIELD = "iw_so_invoice_status"
UNKNOWN = "—"


def _bounded_status(caller_order, company_id):
    """Only the checked compute below may call this module-private function."""
    order = caller_order.with_context(
        {}, allowed_company_ids=[company_id], prefetch_fields=False, active_test=False
    ).sudo()
    if order.company_id.id != company_id or order.state != "sale":
        return UNKNOWN
    lines = order.order_line.filtered(lambda line: not line.display_type)
    if not lines or any(line.company_id.id != company_id or line.is_downpayment for line in lines):
        return UNKNOWN

    # Establish exact identity before reading document fields, including cancelled history.
    linked_ids = set(lines.mapped("invoice_lines").ids)
    invoice_lines = order.env["account.move.line"].search([
        ("id", "in", list(linked_ids)), ("company_id", "=", company_id),
    ], order="id")
    if set(invoice_lines.ids) != linked_ids:
        return UNKNOWN
    order_line_ids = set(lines.ids)
    for line in invoice_lines:
        if len(line.sale_line_ids) != 1 or line.sale_line_ids.id not in order_line_ids:
            return UNKNOWN
    move_ids = set(invoice_lines.mapped("move_id").ids)
    moves = order.env["account.move"].search([
        ("id", "in", list(move_ids)), ("company_id", "=", company_id),
        ("move_type", "=", "out_invoice"),
    ], order="id")
    if set(moves.ids) != move_ids or any(move.reversed_entry_id for move in moves):
        return UNKNOWN
    if move_ids and order.env["account.move"].search_count([
        ("company_id", "=", company_id), ("reversed_entry_id", "in", list(move_ids)),
    ], limit=1):
        return UNKNOWN
    # Only per-line quantities with unambiguous SO attribution are supported.
    if move_ids and order.env["account.move.line"].search_count([
        ("company_id", "=", company_id), ("move_id", "in", list(move_ids)),
        ("sale_line_ids", "any", [("order_id", "!=", order.id)]),
    ], limit=1):
        return UNKNOWN

    states = set(moves.mapped("state"))
    if states not in (set(), {"cancel"}, {"draft"}, {"posted"}):
        return UNKNOWN
    for line in lines:
        rounding = line.product_uom_id.rounding
        if not rounding or rounding <= 0:
            return UNKNOWN
        ordered, billed, remaining = line.product_uom_qty, line.qty_invoiced, line.qty_to_invoice
        if float_compare(ordered, 0, precision_rounding=rounding) <= 0:
            return UNKNOWN
        if states in (set(), {"cancel"}):
            if float_compare(billed, 0, precision_rounding=rounding) != 0:
                return UNKNOWN
            remaining_sign = float_compare(remaining, 0, precision_rounding=rounding)
            if remaining_sign < 0:
                return UNKNOWN
        elif (float_compare(billed, ordered, precision_rounding=rounding) != 0
              or float_compare(remaining, 0, precision_rounding=rounding) != 0):
            return UNKNOWN
    if states == {"draft"}:
        return "Draft Invoice"
    if states == {"posted"}:
        return "Posted Invoice"
    return "Sales Order"


class SaleOrder(models.Model):
    _inherit = "sale.order"

    iw_so_invoice_status = fields.Char(
        string="Status", compute="_compute_iw_so_invoice_status", compute_sudo=False,
        readonly=True, store=False, copy=False, groups="sales_team.group_sale_salesman",
    )

    @api.depends_context("uid", "company", "active_test")
    @api.depends(
        "state", "company_id", "order_line.display_type", "order_line.is_downpayment",
        "order_line.product_uom_qty", "order_line.product_uom_id.rounding",
        "order_line.qty_invoiced", "order_line.qty_to_invoice",
        "order_line.invoice_lines.sale_line_ids", "order_line.invoice_lines.move_id.state",
        "order_line.invoice_lines.move_id.move_type",
        "order_line.invoice_lines.move_id.reversed_entry_id",
        "order_line.invoice_lines.move_id.reversal_move_ids",
        "order_line.invoice_lines.move_id.line_ids.sale_line_ids",
    )
    def _compute_iw_so_invoice_status(self):
        allowed = not self.env.su and self.env.user.has_group("sales_team.group_sale_salesman")
        for order in self:
            value = UNKNOWN
            if allowed and isinstance(order.id, int) and order.id > 0:
                try:
                    order.check_access("read")
                    company_id = order.env.company.id
                    if order.company_id.id == company_id and order.state == "sale":
                        value = _bounded_status(order, company_id)
                except (AccessError, MissingError):
                    value = UNKNOWN
            order.iw_so_invoice_status = value

    @api.model_create_multi
    def create(self, vals_list):
        if ("default_" + STATUS_FIELD in self.env.context
                or any(STATUS_FIELD in vals for vals in vals_list)):
            raise AccessError("Sales order invoice status is read-only.")
        return super().create(vals_list)

    def write(self, vals):
        if STATUS_FIELD in vals:
            raise AccessError("Sales order invoice status is read-only.")
        return super().write(vals)
