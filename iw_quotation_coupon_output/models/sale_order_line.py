from odoo import api, models


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    @api.model_create_multi
    def create(self, vals_list):
        default_order = self.env.context.get('default_order_id')
        orders = self.env['sale.order'].browse([
            order_id for vals in vals_list if (order_id := vals.get('order_id', default_order))
        ])
        orders._iw_lock_quote_line_mutation()
        lines = super().create(vals_list)
        lines.order_id._iw_update_coupon_provenance()
        lines.order_id._iw_bump_quote_dispatch_revision()
        return lines

    def write(self, vals):
        orders = self.order_id | self.env['sale.order'].browse(vals.get('order_id'))
        orders._iw_lock_quote_line_mutation()
        if {'coupon_id', 'order_id', 'reward_id'}.intersection(vals):
            orders._iw_update_coupon_provenance()
            result = super().write(vals)
            self.order_id._iw_update_coupon_provenance()
        else:
            result = super().write(vals)
        (orders | self.order_id)._iw_bump_quote_dispatch_revision()
        return result

    def unlink(self):
        orders = self.order_id
        orders._iw_lock_quote_line_mutation()
        orders._iw_update_coupon_provenance()
        result = super().unlink()
        orders._iw_bump_quote_dispatch_revision()
        return result
