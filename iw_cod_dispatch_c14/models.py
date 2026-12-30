import hashlib
import json
import math

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

_COD_METHOD = 'cod'
_APPROVAL_SCOPE = 'r17_direct_sales_new_orders_v2'
_PAIR_CONTRACT = 'r195_release_companion_pair_v1'
_SNAPSHOT_FIELD = 'iw_c14_cod_approval'
_SNAPSHOT_KEYS = {
    'scope', 'method', 'order', 'channel', 'company', 'partner', 'commercial_partner',
    'invoice_partner', 'currency', 'payment_term', 'total', 'required',
    'line_digest', 'declared_by', 'date',
}


# R195 candidate shared order-revision fence. Only enrolled orders are affected.
_C14_HEADER_MUTATIONS = {
    'company_id', 'partner_id', 'partner_invoice_id', 'currency_id', 'pricelist_id',
    'payment_term_id', 'prepayment_percent', 'prepayment_amount',
    'x_sales_channel_id', 'x_planned_payment_method', 'order_line', 'state',
    'iw_posted_delivery_order', 'amount_total',
}
_C14_LINE_MUTATIONS = {
    'order_id', 'display_type', 'product_id', 'product_uom_id',
    'product_uom_qty', 'price_unit', 'discount', 'tax_ids',
}

def _c14_lock_enrolled_orders(orders, check_order_write=False):
    scoped = orders.filtered('iw_ds_scope_enrolled')
    if scoped:
        if check_order_write:
            scoped.check_access('write')
        scoped._iw_c14_lock_for_arrangement()

def _c14_finance_orders(moves):
    # Resolve only existing native links: managed invoice, its reversed entry,
    # invoices related by current reconciliations to payment/entry lines.
    # Finance roles do not acquire Sales write rights; technical lock only.
    moves = moves.sudo().exists()
    lines = moves.line_ids
    partials = lines.matched_debit_ids | lines.matched_credit_ids
    related = moves | partials.debit_move_id.move_id | partials.credit_move_id.move_id
    related |= related.reversed_entry_id
    return related.iw_managed_sale_order_id.filtered(
        lambda order: order.iw_ds_scope_enrolled and order._iw_c14_payment_method() == _COD_METHOD
    )

def _c14_lock_finance_moves(moves):
    _c14_lock_enrolled_orders(_c14_finance_orders(moves))


def _finite_number(value):
    return type(value) in (int, float) and math.isfinite(value)


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    # Preserve the technical field name, not the deprecated R15 approval policy.
    # The only valid R17 snapshot is a fresh, explicit Sales arrangement.
    iw_c14_cod_approval = fields.Json(string='COD arrangement snapshot', readonly=True, copy=False)
    iw_c14_can_record_cod = fields.Boolean(compute='_compute_iw_c14_arrangement_controls')
    iw_c14_can_clear_cod = fields.Boolean(compute='_compute_iw_c14_arrangement_controls')
    iw_c14_cod_arrangement_valid = fields.Boolean(compute='_compute_iw_c14_arrangement_controls')

    def _iw_r15_cod_scope_contract(self):
        # Companion provider verifies this private contract and exact installed
        # module version before enrolling prospective orders.
        return _PAIR_CONTRACT

    @api.model_create_multi
    def create(self, vals_list):
        if ('default_' + _SNAPSHOT_FIELD in self.env.context
                or any(_SNAPSHOT_FIELD in vals for vals in vals_list)):
            raise AccessError('Use the COD arrangement action; snapshots are server-managed.')
        return super().create([dict(vals, iw_c14_cod_approval=False) for vals in vals_list])

    def write(self, vals):
        if _SNAPSHOT_FIELD in vals:
            raise AccessError('Use the COD arrangement action; snapshots are server-managed.')
        if _C14_HEADER_MUTATIONS.intersection(vals):
            _c14_lock_enrolled_orders(self, check_order_write=True)
        # The required prepayment input is not part of the provider's original
        # synced-header set. Once latched, do not allow a direct change to this
        # financial condition; changed commercial lines still fail the snapshot
        # match until separately handled by a reviewed amendment process.
        if {'prepayment_percent', 'prepayment_amount'}.intersection(vals):
            for order in self:
                if (order.iw_ds_scope_enrolled
                        and (order.iw_posted_delivery_order or order.state not in ('draft', 'sent'))
                        and order._iw_c14_payment_method() == _COD_METHOD
                        and any(key in vals and vals[key] != order[key]
                                for key in ('prepayment_percent', 'prepayment_amount'))):
                    raise AccessError('COD prepayment is locked after Direct Sales confirmation.')
        return super().write(vals)

    def _iw_c14_payment_method(self):
        self.ensure_one()
        return self['x_planned_payment_method'] if 'x_planned_payment_method' in self._fields else False

    def _iw_c14_actor_allowed(self):
        self.ensure_one()
        user = self.env.user
        return bool(
            not self.env.su and user.active and not user.share
            and user.has_group('sales_team.group_sale_salesman')
            and self.company_id == self.env.company
            and self.env['sale.order'].has_access('create')
            and self.has_access('create') and self.has_access('write')
        )

    def _iw_c14_draft_scope(self):
        self.ensure_one()
        return bool(self.iw_ds_scope_enrolled and self._iw_is_dispatch_channel()
                    and self.state in ('draft', 'sent') and not self.iw_posted_delivery_order)

    def _iw_c14_commercial_lines_digest(self):
        self.ensure_one()
        # Bind product, quantity, UoM, unit price, discount and tax identities.
        # IDs and order are canonical; reordering display rows has no effect.
        lines = []
        for line in self.order_line:
            if line.display_type:
                continue
            # Onchange can expose virtual NewId objects. A snapshot is only
            # current for saved lines; never sort/JSON-serialize virtual IDs.
            if type(line.id) is not int or line.id <= 0:
                return None
            values = (line.product_uom_qty, line.price_unit, line.discount)
            if not all(_finite_number(value) for value in values):
                return None
            lines.append([line.id, line.product_id.id, line.product_uom_id.id,
                          *values, sorted(line.tax_ids.ids)])
        payload = json.dumps(sorted(lines), allow_nan=False, separators=(',', ':')).encode()
        return hashlib.sha256(payload).hexdigest()

    def _iw_c14_amounts(self):
        self.ensure_one()
        currency = self.currency_id
        raw = (self.prepayment_amount, self.amount_total)
        if not all(_finite_number(value) for value in raw) or raw[0] < 0 or raw[1] <= 0:
            return None
        required, total = (currency.round(value) for value in raw)
        # Explicit full COD (= 0) or a partial prepayment with balance due
        # at delivery. Full prepayment uses the normal non-COD route.
        if (not all(_finite_number(value) for value in (required, total)) or required < 0
                or (raw[0] > 0 and currency.compare_amounts(required, 0) == 0)
                or currency.compare_amounts(total, 0) <= 0
                or currency.compare_amounts(required, total) >= 0):
            return None
        return required, total

    def _iw_c14_current_anchor(self):
        self.ensure_one()
        if (type(self.id) is not int or self.id <= 0
                or not self.iw_ds_scope_enrolled or not self._iw_is_dispatch_channel()):
            return None
        if self._iw_c14_payment_method() != _COD_METHOD:
            return None
        if not self.partner_id or not self.partner_invoice_id or not self.currency_id:
            return None
        amounts = self._iw_c14_amounts()
        digest = self._iw_c14_commercial_lines_digest()
        if amounts is None or digest is None:
            return None
        required, total = amounts
        return {
            'scope': _APPROVAL_SCOPE, 'method': _COD_METHOD, 'order': self.id,
            'channel': self.x_sales_channel_id.id, 'company': self.company_id.id,
            'partner': self.partner_id.id, 'commercial_partner': self.partner_id.commercial_partner_id.id,
            'invoice_partner': self.partner_invoice_id.id,
            'currency': self.currency_id.id, 'payment_term': self.payment_term_id.id or False,
            'total': total, 'required': required, 'line_digest': digest,
        }

    def _iw_c14_arrangement_matches(self):
        self.ensure_one()
        a = self.iw_c14_cod_approval
        if (type(a) is not dict or set(a) != _SNAPSHOT_KEYS
                or a.get('scope') != _APPROVAL_SCOPE
                or type(a.get('declared_by')) is not int or a['declared_by'] <= 0
                or not isinstance(a.get('date'), str) or not a['date']
                or not all(_finite_number(a.get(key)) for key in ('required', 'total'))):
            return False
        anchor = self._iw_c14_current_anchor()
        if anchor is None:
            return False
        for key, current in anchor.items():
            if key in ('required', 'total'):
                if self.currency_id.compare_amounts(a[key], current) != 0:
                    return False
            # Equality alone would treat True as integer 1: require exact type.
            elif type(a.get(key)) is not type(current) or a[key] != current:
                return False
        return True

    def _iw_c14_require_arrangement_actor(self):
        self.ensure_one()
        # Match native Sales posting's proven Sales group and current-company
        # boundary, with explicit create and order-specific write/create checks.
        # An admin/Finance Manager without the same Sales rights is not a bypass.
        if not self._iw_c14_actor_allowed():
            raise AccessError('An authorised Sales user with native order create/write access in this company is required.')
        self.env['sale.order'].check_access('create')
        self.check_access('create')
        self.check_access('write')

    @api.depends('state', 'iw_ds_scope_enrolled', 'iw_posted_delivery_order',
                 'iw_c14_cod_approval', 'prepayment_percent', 'amount_total', 'partner_id',
                 'partner_invoice_id', 'payment_term_id', 'currency_id', 'order_line')
    @api.depends_context('uid', 'company')
    def _compute_iw_c14_arrangement_controls(self):
        for order in self:
            # Do not reference Studio fields in dependencies or XML: the
            # inactive clean Development install may not yet have those fields.
            scoped = order._iw_c14_draft_scope() and order._iw_c14_actor_allowed()
            order.iw_c14_can_record_cod = bool(scoped and order._iw_c14_payment_method() == _COD_METHOD)
            order.iw_c14_can_clear_cod = bool(scoped and order.iw_c14_cod_approval)
            order.iw_c14_cod_arrangement_valid = bool(order._iw_c14_arrangement_matches())

    def _iw_c14_lock_for_arrangement(self):
        # Existing provider locks the same order for posting, draft sync and
        # dispatch. Re-read the current order and line values after acquisition.
        self._iw_lock_attribution()
        self.invalidate_recordset()
        self.mapped('order_line').invalidate_recordset()

    def action_iw_c14_record_cod_arrangement(self):
        self.ensure_one()
        self._iw_c14_require_arrangement_actor()
        self._iw_c14_lock_for_arrangement()
        self._iw_c14_require_arrangement_actor()
        if not self._iw_c14_draft_scope():
            raise UserError('Record COD arrangements only on a newly enrolled Direct Sales draft quotation.')
        snapshot = self._iw_c14_current_anchor()
        if snapshot is None:
            raise UserError('Select COD and enter a valid zero or partial prepayment; a balance must remain due on delivery.')
        snapshot.update(declared_by=self.env.uid, date=fields.Datetime.to_string(fields.Datetime.now()))
        # No sudo; only this checked method can write the protected snapshot.
        super(SaleOrder, self).write({_SNAPSHOT_FIELD: snapshot})
        if not self._iw_c14_arrangement_matches():
            raise UserError('COD arrangement changed during recording; transaction cancelled.')
        return True

    def action_iw_c14_clear_cod_arrangement(self):
        self.ensure_one()
        self._iw_c14_require_arrangement_actor()
        self._iw_c14_lock_for_arrangement()
        self._iw_c14_require_arrangement_actor()
        if not self._iw_c14_draft_scope():
            raise UserError('Clear COD arrangements only on a newly enrolled Direct Sales draft quotation.')
        super(SaleOrder, self).write({_SNAPSHOT_FIELD: False})
        return True

    def action_iw_c14_approve_cod(self):
        # Never preserve the deprecated blanket Finance Manager approval
        # action as a parallel permission path.
        raise UserError('Use Record COD Arrangement as an authorised Sales user.')

    def _iw_c14_check_confirm_arrangements(self):
        for order in self.filtered('iw_ds_scope_enrolled'):
            if order._iw_c14_payment_method() == _COD_METHOD:
                if not order._iw_c14_arrangement_matches():
                    raise UserError('Record or refresh the agreed COD arrangement before confirming this Direct Sales order.')
            elif order.iw_c14_cod_approval:
                raise UserError('Clear the stale COD arrangement before confirming a different payment method.')

    def action_confirm(self):
        scoped = self.filtered('iw_ds_scope_enrolled')
        if not scoped:
            return super().action_confirm()
        scoped.check_access('write')
        scoped._iw_c14_lock_for_arrangement()
        scoped._iw_c14_check_confirm_arrangements()
        result = super().action_confirm()
        scoped._iw_c14_check_confirm_arrangements()
        return result


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    @api.model_create_multi
    def create(self, vals_list):
        default = self.default_get(['order_id']).get('order_id') if any(
            'order_id' not in vals for vals in vals_list) else False
        ids = {vals.get('order_id', default) for vals in vals_list} - {None, False}
        _c14_lock_enrolled_orders(self.env['sale.order'].browse(sorted(ids)), check_order_write=True)
        return super().create(vals_list)

    def write(self, vals):
        if _C14_LINE_MUTATIONS.intersection(vals):
            self.check_access('write')
            orders = self.order_id | self.env['sale.order'].browse(vals.get('order_id') or [])
            _c14_lock_enrolled_orders(orders, check_order_write=True)
        return super().write(vals)

    def unlink(self):
        self.check_access('unlink')
        _c14_lock_enrolled_orders(self.order_id, check_order_write=True)
        return super().unlink()


class AccountPartialReconcile(models.Model):
    _inherit = 'account.partial.reconcile'

    @api.model_create_multi
    def create(self, vals_list):
        # Called by the native accounting engine after its own access checks;
        # do not grant access, change receipt records or impersonate Finance.
        ids = {vals.get(key) for vals in vals_list for key in ('debit_move_id', 'credit_move_id')} - {None, False}
        _c14_lock_finance_moves(self.env['account.move.line'].browse(sorted(ids)).move_id)
        return super().create(vals_list)

    def write(self, vals):
        ids = {vals.get(key) for key in ('debit_move_id', 'credit_move_id')} - {None, False}
        moves = self.debit_move_id.move_id | self.credit_move_id.move_id | self.env['account.move.line'].browse(sorted(ids)).move_id
        _c14_lock_finance_moves(moves)
        return super().write(vals)

    def unlink(self):
        _c14_lock_finance_moves(self.debit_move_id.move_id | self.credit_move_id.move_id)
        return super().unlink()



class AccountMove(models.Model):
    _inherit = 'account.move'

    def write(self, vals):
        if {'state', 'reversed_entry_id', 'partner_id', 'company_id', 'currency_id',
            'move_type', 'line_ids', 'invoice_line_ids', 'origin_payment_id'}.intersection(vals):
            self.check_access('write')
            _c14_lock_finance_moves(self | self.browse(vals.get('reversed_entry_id') or []))
        return super().write(vals)

    def _post(self, soft=True):
        _c14_lock_finance_moves(self)
        return super()._post(soft=soft)

    @api.model_create_multi
    def create(self, vals_list):
        ids = {vals.get('reversed_entry_id') for vals in vals_list} - {None, False}
        _c14_lock_finance_moves(self.browse(sorted(ids)))
        return super().create(vals_list)

    def unlink(self):
        self.check_access('unlink')
        _c14_lock_finance_moves(self)
        return super().unlink()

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
                    # A posted native reversal of the receipt journal entry
                    # disqualifies the original payment even when it remains
                    # reconciled to the invoice and payment.state is unchanged.
                    and pay.move_id == counterpart.move_id
                    and not counterpart.move_id.reversed_entry_id
                    and not counterpart.move_id.reversal_move_ids.filtered(
                        lambda move: move.state == 'posted')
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
        inv, so = self.sudo(), order.sudo()
        if not so.iw_ds_scope_enrolled:
            # Older orders and all other channels retain the provider's exact
            # native behaviour. No new configuration or approval is imposed.
            return super()._iw_dispatch_is_paid_or_approved(order)
        if (not so._iw_is_dispatch_channel() or not so.iw_posted_delivery_order
                or so.state != 'sale' or inv.iw_managed_sale_order_id != so):
            return False
        method = so._iw_c14_payment_method()
        snapshot = so.iw_c14_cod_approval
        if method != _COD_METHOD:
            # Preserve R15's fail-closed non-COD branch, including no use of
            # the historical mutable global shortcut on enrolled orders.
            legacy_key = self.env['ir.config_parameter'].sudo().get_str(
                'iw_posted_delivery.cod_key')
            if not method or snapshot or method == legacy_key:
                return False
            return inv._iw_ds_non_cod_dispatch_is_paid_or_approved(so)
        # Explicit Sales arrangement, never native default-zero eligibility.
        # No extra Finance Manager approval; actual receipts remain separate.
        if not so._iw_c14_arrangement_matches():
            return False
        cur = inv.currency_id
        if (inv.state != 'posted' or inv.move_type != 'out_invoice'
                or inv.iw_managed_sale_order_id != so or inv.company_id != so.company_id
                or inv.commercial_partner_id != so.partner_id.commercial_partner_id
                or inv.partner_id != so.partner_invoice_id
                or inv.currency_id != so.currency_id):
            return False
        # Conservative candidate: one complete invoice, no posted reversal
        # or credit note. Keep the prior actual-financial-reconciliation fences.
        if so.invoice_ids.filtered(lambda m: m.state == 'posted' and m.move_type in ('out_invoice', 'out_refund')) != inv:
            return False
        if inv.reversal_move_ids.filtered(lambda m: m.state == 'posted'):
            return False
        req, total = snapshot['required'], snapshot['total']
        if (not _finite_number(inv.amount_total)
                or cur.compare_amounts(inv.amount_total, total) != 0):
            return False
        received = inv._iw_c14_verified_receipts()
        return _finite_number(received) and received >= 0 and cur.compare_amounts(received, req) >= 0

class AccountPayment(models.Model):
    _inherit = 'account.payment'

    def write(self, vals):
        if {'state', 'payment_type', 'partner_id', 'company_id', 'currency_id',
            'amount', 'move_id', 'payment_method_line_id', 'journal_id'}.intersection(vals):
            self.check_access('write')
            _c14_lock_finance_moves(self.move_id | self.env['account.move'].browse(vals.get('move_id') or []))
        return super().write(vals)

    def unlink(self):
        self.check_access('unlink')
        _c14_lock_finance_moves(self.move_id)
        return super().unlink()


class AccountMoveLine(models.Model):
    _inherit = 'account.move.line'

    @api.model_create_multi
    def create(self, vals_list):
        default = self.default_get(['move_id']).get('move_id') if any(
            'move_id' not in vals for vals in vals_list) else False
        ids = {vals.get('move_id', default) for vals in vals_list} - {None, False}
        _c14_lock_finance_moves(self.env['account.move'].browse(sorted(ids)))
        return super().create(vals_list)

    def write(self, vals):
        if {'move_id', 'account_id', 'partner_id', 'currency_id', 'amount_currency',
            'debit', 'credit', 'balance', 'display_type'}.intersection(vals):
            self.check_access('write')
            _c14_lock_finance_moves(self.move_id | self.env['account.move'].browse(vals.get('move_id') or []))
        return super().write(vals)

    def unlink(self):
        self.check_access('unlink')
        _c14_lock_finance_moves(self.move_id)
        return super().unlink()
