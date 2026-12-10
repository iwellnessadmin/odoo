from collections import Counter

from psycopg2.errors import LockNotAvailable

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.fields import Command
from odoo.tools import SQL, float_round


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    iw_quote_coupon_provenance = fields.Selection(
        [('ordinary', 'No Coupon recorded'), ('coupon', 'Coupon used on quotation')],
        readonly=True, copy=False,
    )
    iw_quote_dispatch_revision = fields.Integer(readonly=True, copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        self._iw_check_provenance_input(vals_list)
        orders = super(SaleOrder, self.with_context(default_iw_quote_coupon_provenance=False, default_iw_quote_dispatch_revision=0)).create(vals_list)
        orders._iw_update_coupon_provenance(new=True)
        return orders

    def write(self, vals):
        self._iw_check_provenance_input([vals])
        coupon_fields = {'applied_coupon_ids', 'coupon_point_ids', 'order_line'}
        if coupon_fields.intersection(vals):
            self._iw_lock_quote_line_mutation()
            self._iw_update_coupon_provenance()
            result = super().write(vals)
            self._iw_update_coupon_provenance()
            return result
        return super().write(vals)

    def _iw_check_provenance_input(self, vals_list):
        if any({'iw_quote_coupon_provenance', 'iw_quote_dispatch_revision'}.intersection(vals) for vals in vals_list):
            raise AccessError(self.env._('Quotation Coupon history is maintained by Sales.'))

    def _iw_lock_quote_line_mutation(self):
        orders = self.filtered('id')
        if orders:
            orders.check_access('read')
            self.env.cr.execute(SQL(
                'SELECT id FROM sale_order WHERE id IN %s ORDER BY id FOR NO KEY UPDATE',
                tuple(orders.ids),
            ))

    def _iw_bump_quote_dispatch_revision(self):
        if self:
            self.env.cr.execute(SQL(
                'UPDATE sale_order SET iw_quote_dispatch_revision = COALESCE(iw_quote_dispatch_revision, 0) + 1 '
                'WHERE id IN %s',
                tuple(self.ids),
            ))
            self.invalidate_recordset(['iw_quote_dispatch_revision'], flush=False)

    def _iw_update_coupon_provenance(self, new=False):
        candidates = self.sudo().filtered(lambda order: order.iw_quote_coupon_provenance != 'coupon')
        for order in candidates:
            cards = order.applied_coupon_ids | order.order_line.coupon_id | order.coupon_point_ids.coupon_id
            if any(card.program_id.program_type == 'coupons' for card in cards):
                super(SaleOrder, order).write({'iw_quote_coupon_provenance': 'coupon'})
            elif new and not order.iw_quote_coupon_provenance:
                super(SaleOrder, order).write({'iw_quote_coupon_provenance': 'ordinary'})

    def _iw_is_ordinary_quotation(self):
        self.ensure_one()
        return (
            self.state in ('draft', 'sent')
            and self.iw_quote_coupon_provenance == 'ordinary'
            and not self._iw_selected_coupons()
        )

    def _iw_selected_coupons(self):
        self.ensure_one()
        if self.state not in ('draft', 'sent'):
            return self.env['loyalty.card']
        if 'website_id' in self._fields and self.website_id:
            return self.env['loyalty.card']
        self.check_access('read')
        lines = self.order_line
        lines.check_access('read')
        cards = self.applied_coupon_ids | lines.coupon_id
        if not cards:
            return cards
        cards.check_access('read')
        return cards.filtered(lambda card: card.program_id.program_type == 'coupons')

    def _iw_quote_review_required(self, reason):
        self.ensure_one()
        raise UserError(self.env._(
            'Quotation %(quotation)s needs Sales review. %(reason)s Current total: '
            '%(amount)s %(currency)s.',
            quotation=self.name,
            reason=reason,
            amount=self.amount_total,
            currency=self.currency_id.name,
        ))

    def _iw_lock_coupon_input(self, records):
        if not records:
            return
        records.check_access('read')
        try:
            with self.env.cr.savepoint(flush=False):
                self.env.cr.execute(SQL(
                    'SELECT id FROM %s WHERE id IN %s ORDER BY id FOR SHARE NOWAIT',
                    SQL.identifier(records._table),
                    tuple(records.ids),
                ))
        except LockNotAvailable:
            self._iw_quote_review_required(self.env._('The quotation or selected Coupon is being updated. Try again.'))

    def _iw_coupon_amount_shadow(self, source_lines, reward_values=()):
        """Build an unsaved quotation for native tax and fixed-reward calculations."""
        self.ensure_one()
        line_vals = [{
            'product_id': line.product_id.id,
            'name': line.name,
            'display_type': line.display_type,
            'product_uom_id': line.product_uom_id.id,
            'product_uom_qty': line.product_uom_qty,
            'price_unit': line.price_unit,
            'discount': line.discount,
            'tax_ids': [Command.set(line.tax_ids.ids)],
            'sequence': line.sequence,
            'is_downpayment': line.is_downpayment,
        } for line in source_lines]
        shadow = self.env['sale.order'].new({
            'partner_id': self.partner_id.id,
            'partner_invoice_id': self.partner_invoice_id.id,
            'partner_shipping_id': self.partner_shipping_id.id,
            'company_id': self.company_id.id,
            'currency_id': self.currency_id.id,
            'pricelist_id': self.pricelist_id.id,
            'fiscal_position_id': self.fiscal_position_id.id,
            'payment_term_id': self.payment_term_id.id,
            'date_order': self.date_order,
            'code_enabled_rule_ids': [Command.set(self.code_enabled_rule_ids.ids)],
            'order_line': [Command.create(vals) for vals in (*line_vals, *reward_values)],
        })
        return shadow

    def _iw_reward_lines_match(self, lines, expected):
        if not expected:
            return False
        digits = self.env['decimal.precision'].precision_get('Product Price')

        def line_key(product_id, qty, unit_price, tax_ids, name):
            return (product_id, qty, float_round(unit_price, precision_digits=digits), tuple(sorted(tax_ids)), name)

        actual_keys = Counter(line_key(
            line.product_id.id, line.product_uom_qty, line.price_unit, line.tax_ids.ids, line.name,
        ) for line in lines)
        expected_keys = Counter(line_key(
            vals['product_id'], vals['product_uom_qty'], vals['price_unit'],
            (cmd[1] for cmd in vals['tax_ids'] if cmd[0] == Command.LINK), vals['name'],
        ) for vals in expected)
        points_match = sum(lines.mapped('points_cost')) == sum(vals['points_cost'] for vals in expected)
        return actual_keys == expected_keys and points_match

    def _iw_verify_existing_product_promotion(self, lines, reason):
        """Reprice one native product promotion without claiming or changing it."""
        promotion_lines = lines.filtered('is_reward_line')
        if not promotion_lines:
            return self, lines, []

        source_lines = lines - promotion_lines
        merchandise = source_lines.filtered(lambda line: not line.display_type)
        reward = promotion_lines.reward_id
        card = promotion_lines.coupon_id
        program = card.program_id
        if (
            len(merchandise) != 1 or merchandise.product_uom_qty != 1
            or merchandise.tax_ids or merchandise.discount
            or len(promotion_lines) != 1 or len(reward) != 1 or len(card) != 1 or any(promotion_lines.mapped('tax_ids'))
            or any(line.reward_id != reward or line.coupon_id != card or line.discount
                   for line in promotion_lines)
            or reward.program_id != program or reward not in program.reward_ids
            or program.program_type != 'promotion' or program.trigger != 'auto'
            or program.applies_on != 'current' or program.limit_usage or program.once_per_user
            or not program.rule_ids or reward.reward_type != 'discount'
            or reward.discount_mode != 'percent' or reward.discount_applicability != 'specific'
            or reward.clear_wallet or not 0 < reward.discount < 100
        ):
            self._iw_quote_review_required(reason)

        for records in (card, program, program.rule_ids, reward):
            self._iw_lock_coupon_input(records)

        today = fields.Date.context_today(self.with_context(tz='Asia/Hong_Kong'))
        status = self._program_check_compute_points(program).get(program, {})
        if (
            not card.active or card.partner_id and card.partner_id != self.partner_id
            or card.expiration_date and card.expiration_date < today
            or program.date_from and program.date_from > today
            or program.date_to and program.date_to < today
            or not program.filtered_domain(self._get_program_domain())
            or 'error' in status or 'points' not in status
            or self._get_real_points_for_coupon(card) < 0
        ):
            self._iw_quote_review_required(reason)

        qualification_order = self._iw_coupon_amount_shadow(source_lines)
        try:
            expected = qualification_order._get_reward_line_values(reward, card)
        except UserError:
            self._iw_quote_review_required(reason)
        if not self._iw_reward_lines_match(promotion_lines, expected):
            self._iw_quote_review_required(reason)

        # Native eligibility ignores automatic reward lines. Reflect the verified
        # product promotion in the single eligible product before checking the coupon.
        product = qualification_order.order_line.filtered(lambda line: not line.display_type)
        net_price = merchandise.price_subtotal + sum(promotion_lines.mapped('price_subtotal'))
        if self.currency_id.compare_amounts(net_price, 0) <= 0:
            self._iw_quote_review_required(reason)
        product.update({'price_unit': net_price, 'discount': 0})
        return qualification_order, source_lines, expected

    def _iw_check_coupon_quote_output(self):
        """Release the verified Sales case, with a review error for everything uncertain."""
        for order in self:
            order._iw_check_one_coupon_quote()

    def _iw_check_one_coupon_quote(self):
        self.ensure_one()
        cards = self._iw_selected_coupons()
        if not cards:
            return
        reason = self.env._('The selected Coupon and its discount could not be verified.')
        if len(cards) != 1 or cards not in self.applied_coupon_ids:
            self._iw_quote_review_required(reason)

        card = cards
        program = card.program_id
        selected = self.order_line.filtered(lambda line: line.coupon_id == card)
        rewards = selected.reward_id
        if len(rewards) != 1 or any(line.reward_id != rewards for line in selected):
            self._iw_quote_review_required(reason)
        reward = rewards
        order_lines = self.order_line
        other_lines = order_lines - selected

        # Match the native single-card fixed order discount that Phase A can verify.
        # Mixed reward lines require an independently verifiable product promotion.
        if (
            reward.program_id != program or reward not in program.reward_ids
            or program.applies_on != 'current' or program.trigger != 'with_code'
            or program.limit_usage or program.once_per_user or not program.rule_ids
            or reward.reward_type != 'discount' or reward.discount_mode != 'per_order'
            or reward.discount_applicability != 'order' or reward.clear_wallet
            or any(other_lines.mapped('combo_item_id'))
            or any(other_lines.mapped('is_downpayment'))
            or ('is_delivery' in other_lines._fields and any(other_lines.mapped('is_delivery')))
            or any(line.discount for line in selected)
        ):
            self._iw_quote_review_required(reason)

        for records in (self, order_lines, card, program, program.rule_ids, reward):
            self._iw_lock_coupon_input(records)

        today = fields.Date.context_today(self.with_context(tz='Asia/Hong_Kong'))
        if not card.active:
            self._iw_quote_review_required(self.env._('The selected Coupon is inactive.'))
        if card.partner_id and card.partner_id != self.partner_id:
            self._iw_quote_review_required(self.env._('The selected Coupon belongs to another customer.'))
        if card.expiration_date and card.expiration_date < max(today, self._get_confirmed_tx_create_date()):
            self._iw_quote_review_required(self.env._('The selected Coupon has expired.'))
        if card.points < reward.required_points:
            self._iw_quote_review_required(self.env._('The selected Coupon has insufficient balance.'))
        if (
            program.date_from and program.date_from > today
            or program.date_to and program.date_to < today
            or not program.filtered_domain(self._get_program_domain())
        ):
            self._iw_quote_review_required(self.env._('The selected Coupon Program no longer applies.'))
        qualification_order, source_lines, promotion_values = self._iw_verify_existing_product_promotion(
            other_lines, reason,
        )
        native_status = qualification_order._program_check_compute_points(program).get(program, {})
        if 'error' in native_status:
            self._iw_quote_review_required(native_status['error'])
        if 'points' not in native_status:
            self._iw_quote_review_required(reason)

        shadow = self._iw_coupon_amount_shadow(source_lines, promotion_values)
        try:
            expected = shadow._get_reward_line_values(reward, card)
        except UserError:
            self._iw_quote_review_required(reason)
        if not expected:
            self._iw_quote_review_required(reason)

        recomputed = self._iw_coupon_amount_shadow(source_lines, (*promotion_values, *expected))
        totals_match = all(self.currency_id.compare_amounts(self[field], recomputed[field]) == 0
                           for field in ('amount_untaxed', 'amount_tax', 'amount_total'))
        if not self._iw_reward_lines_match(selected, expected) or not totals_match:
            self._iw_quote_review_required(self.env._(
                'Native pricing now gives %(amount)s %(currency)s. Review the Coupon and discount before output.',
                amount=recomputed.amount_total,
                currency=self.currency_id.name,
            ))

    def action_quotation_send(self):
        coupon_orders = self.filtered(lambda order: order._iw_selected_coupons())
        if coupon_orders and len(self) != 1:
            coupon_orders[0]._iw_quote_review_required(self.env._('Open this Coupon quotation individually.'))
        coupon_orders._iw_check_coupon_quote_output()
        return super().action_quotation_send()
