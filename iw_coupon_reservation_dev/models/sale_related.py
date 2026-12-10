from odoo import api, models
from odoo.exceptions import UserError

from .workflow import current_operation, lock_sale_orders


def guard_reserved_orders(env, orders):
    if not orders:
        return
    orders.check_access("read")
    store = lock_sale_orders(env, orders)
    rows = store.get_for_orders(orders.ids, include_released=True)
    active = current_operation(env.cr)
    for row in rows:
        if active and active.order_id == row.order_id and active.phase in ("confirm", "cancel"):
            continue
        raise UserError(env._("Preserve the commercial lines and Coupon links of the original reserved order."))


class SaleOrderLine(models.Model):
    _inherit = "sale.order.line"

    @api.model_create_multi
    def create(self, vals_list):
        default_order = self.env.context.get("default_order_id")
        orders = self.env["sale.order"].browse([
            order_id for vals in vals_list if (order_id := vals.get("order_id", default_order))
        ])
        guard_reserved_orders(self.env, orders)
        return super().create(vals_list)

    def write(self, vals):
        commercial = {
            "order_id", "product_id", "product_uom_id", "product_uom_qty", "price_unit", "discount",
            "tax_ids", "display_type", "is_downpayment", "reward_id", "coupon_id", "points_cost",
        }
        if commercial.intersection(vals):
            orders = self.order_id | self.env["sale.order"].browse(vals.get("order_id"))
            guard_reserved_orders(self.env, orders)
        return super().write(vals)

    def unlink(self):
        guard_reserved_orders(self.env, self.order_id)
        return super().unlink()


class SaleCouponPoints(models.Model):
    _inherit = "sale.order.coupon.points"

    @api.model_create_multi
    def create(self, vals_list):
        default_order = self.env.context.get("default_order_id")
        orders = self.env["sale.order"].browse([
            order_id for vals in vals_list if (order_id := vals.get("order_id", default_order))
        ])
        guard_reserved_orders(self.env, orders)
        return super().create(vals_list)

    def write(self, vals):
        guard_reserved_orders(self.env, self.order_id | self.env["sale.order"].browse(vals.get("order_id")))
        return super().write(vals)

    def unlink(self):
        guard_reserved_orders(self.env, self.order_id)
        return super().unlink()
