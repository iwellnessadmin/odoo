from odoo import _, api, fields, models
from odoo.exceptions import UserError


DELIVERY_METHOD = "x_delivery_method"
# Warehouse codes from the existing confirmation routing in CFG-0185.
WAREHOUSE_BY_METHOD = {
    "local_courier": "TM",
    "sf_express": "KB",
    "customer_pickup": "KB",
    "overseas_courier": "KB",
    "hktvmall_delivery": "HKTV",
}


class SaleOrderDeliveryAmendment(models.Model):
    _inherit = "sale.order"

    iw_can_amend_delivery_method = fields.Boolean(compute="_compute_iw_can_amend_delivery_method")

    @api.depends(
        "state", "locked", "iw_attribution_revision", "invoice_ids.state",
        "warehouse_id", "warehouse_id.active", "picking_ids.state", "picking_ids.move_ids.state",
    )
    @api.depends_context("uid", "company")
    def _compute_iw_can_amend_delivery_method(self):
        for order in self:
            order.iw_can_amend_delivery_method = bool(
                order.state == "sale" and order.has_access("write") and order._iw_delivery_method_is_open()
            )

    def _iw_delivery_method_is_open(self):
        self.ensure_one()
        order = self.sudo()
        warehouse = order.warehouse_id
        if order.locked or not warehouse.active or warehouse.company_id != order.company_id:
            return False
        if any(
            invoice.state == "posted" or invoice._iw_attribution_snapshot().lock_active
            for invoice in order._iw_invoices_for_lock()
        ):
            return False
        transfers = order.picking_ids.filtered(lambda picking: picking.state != "cancel")
        return not any(picking.state == "done" for picking in transfers) and not any(
            move.state == "done" for move in transfers.move_ids
        )

    def write(self, vals):
        if DELIVERY_METHOD in vals:
            changed = self.filtered(lambda order: order.state == "sale" and order[DELIVERY_METHOD] != vals[DELIVERY_METHOD])
            if changed:
                changed.check_access("write")
                changed._iw_lock_attribution()
                changed.invalidate_recordset(["locked", "warehouse_id", "invoice_ids", "picking_ids"])
                for order in changed:
                    warehouse = order.sudo().warehouse_id
                    if not order._iw_delivery_method_is_open():
                        raise UserError(_("Delivery Method can be changed before the invoice is posted and the order is delivered."))
                    if (
                        WAREHOUSE_BY_METHOD.get(vals[DELIVERY_METHOD]) != warehouse.code
                        or vals.get("warehouse_id", warehouse.id) != warehouse.id
                        or vals.get("company_id", order.company_id.id) != order.company_id.id
                    ):
                        raise UserError(_("Select a Delivery Method for this order’s current warehouse."))
        return super().write(vals)
