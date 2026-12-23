import math
from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    iw_c14_cod_approval = fields.Json(string='C14 COD approval snapshot', readonly=True, copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        clean = []
        for vals in vals_list:
            if vals.get('iw_c14_cod_approval'):
                raise AccessError('Use the authorized COD approval action.')
            clean.append(dict(vals, iw_c14_cod_approval=False))
        return super().create(clean)

    def write(self, vals):
        if 'iw_c14_cod_approval' in vals:
            raise AccessError('Use the authorized COD approval action.')
        return super().write(vals)

    def action_iw_c14_approve_cod(self):
        self.ensure_one()
        self.check_access('write')
        if not (self.env.user._is_admin() or self.env.user.has_group('account.group_account_manager')):
            raise AccessError('Finance Manager or Administrator approval required.')
        key = self.env['ir.config_parameter'].sudo().get_str('iw_posted_delivery.cod_key')
        if not key or self.x_planned_payment_method != key or self.state not in ('draft', 'sent') or not self._iw_is_dispatch_channel():
            raise UserError('COD approval requires an eligible draft pilot order and configured COD method.')
        cur = self.currency_id
        required = cur.round(self.prepayment_amount)
        if not all(math.isfinite(x) for x in (required, self.amount_total)) or required < 0 or self.amount_total <= 0 or cur.compare_amounts(required, self.amount_total) > 0:
            raise UserError('Invalid agreed COD prepayment.')
        snapshot = {'method': key, 'company': self.company_id.id, 'partner': self.partner_id.id,
                    'currency': cur.id, 'total': self.amount_total, 'required': required,
                    'approved_by': self.env.uid, 'date': fields.Datetime.to_string(fields.Datetime.now())}
        # Direct protected writes are blocked; only this checked operation uses the parent.
        super(SaleOrder, self).write({'iw_c14_cod_approval': snapshot})
        return True


class AccountMove(models.Model):
    _inherit = 'account.move'

    def _iw_c14_verified_receipts(self):
        self.ensure_one()
        partials, _ = self._get_reconciled_invoices_partials()
        total = 0.0
        for _partial, amount, counterpart in partials:
            pay = counterpart.move_id.origin_payment_id
            if not (pay and pay.payment_type == 'inbound'
                    and pay.company_id == self.company_id
                    and pay.commercial_partner_id == self.commercial_partner_id
                    and counterpart.move_id.state == 'posted'
                    and pay.state in ('in_process', 'paid', 'reconciled')
                    and pay.currency_id == self.currency_id
                    and math.isfinite(amount) and amount > 0):
                continue
            liquidity, receivable, writeoff = pay._seek_for_lines()
            if liquidity and counterpart in receivable and not writeoff:
                total += amount
        return total

    def _iw_dispatch_is_paid_or_approved(self, order):
        self.ensure_one()
        key = self.env['ir.config_parameter'].sudo().get_str('iw_posted_delivery.cod_key')
        method = order['x_planned_payment_method'] if 'x_planned_payment_method' in order._fields else False
        if not key or method != key:
            return super()._iw_dispatch_is_paid_or_approved(order)
        # Explicit approval only, not the ordinary native zero prepayment default.
        inv, so = self.sudo(), order.sudo()
        a = so.iw_c14_cod_approval
        if not isinstance(a, dict) or not so._iw_is_dispatch_channel() or so.state != 'sale':
            return False
        cur = inv.currency_id
        if (inv.state != 'posted' or inv.move_type != 'out_invoice'
                or inv.iw_managed_sale_order_id != so or inv.company_id != so.company_id
                or inv.commercial_partner_id != so.partner_id.commercial_partner_id
                or inv.currency_id != so.currency_id or a.get('method') != key
                or a.get('company') != so.company_id.id or a.get('partner') != so.partner_id.id
                or a.get('currency') != cur.id or not a.get('approved_by') or not a.get('date')):
            return False
        # Conservative candidate: one full invoice only; credit notes and foreign currency pathways require separate approval/UAT.
        if so.invoice_ids.filtered(lambda m: m.state == 'posted' and m.move_type in ('out_invoice', 'out_refund')) != inv:
            return False
        if inv.reversal_move_ids.filtered(lambda m: m.state == 'posted'):
            return False
        req, total = a.get('required'), a.get('total')
        if not all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in (req, total)):
            return False
        if (req < 0 or total <= 0 or cur.compare_amounts(req, total) > 0
                or cur.compare_amounts(inv.amount_total, total) != 0
                or cur.compare_amounts(so.amount_total, total) != 0
                or cur.compare_amounts(cur.round(so.prepayment_amount), req) != 0):
            return False
        return cur.compare_amounts(inv._iw_c14_verified_receipts(), req) >= 0
