from collections import Counter
from odoo import api, fields, models, Command, _
from odoo.exceptions import AccessError, UserError, ValidationError

MAP_FIELDS=('iw_cost_channel_enabled','iw_cost_channel_id','iw_cost_analytic_id')

def _assert_account(company, channel, analytic):
    if not channel or not analytic or analytic.company_id != company or not analytic.active or not analytic.plan_id:
        raise ValidationError(_('An active, company-specific analytic account and explicit channel are required.'))

class PosConfig(models.Model):
    _inherit='pos.config'
    iw_cost_channel_enabled=fields.Boolean(copy=False, default=False, string='Allocate native POS FIFO costs')
    iw_cost_channel_id=fields.Many2one('x_sales_channel',copy=False,ondelete='restrict',string='Cost sales channel')
    iw_cost_analytic_id=fields.Many2one('account.analytic.account',copy=False,ondelete='restrict',check_company=True,string='Cost analytic account')

    def _iw_check_map_permission(self, vals_list):
        if not(self.env.su or self.env.user.has_group('base.group_system')) and (
            any(set(MAP_FIELDS).intersection(vals) for vals in vals_list) or any('default_'+n in self.env.context for n in MAP_FIELDS)
        ):
            raise AccessError(_('Only system administrators may configure POS cost routing.'))

    @api.model_create_multi
    def create(self, vals_list):
        self._iw_check_map_permission(vals_list)
        return super().create(vals_list)

    def write(self, vals):
        self._iw_check_map_permission([vals])
        if set(MAP_FIELDS).intersection(vals) and self.env['pos.session'].sudo().search_count([
            ('config_id','in',self.ids),('state','!=','closed')
        ]):
            raise UserError(_('Close the current POS session before changing its cost routing.'))
        return super().write(vals)

    @api.constrains(*MAP_FIELDS,'company_id')
    def _iw_validate_cost_map(self):
        for cfg in self:
            if cfg.iw_cost_channel_enabled:
                _assert_account(cfg.company_id,cfg.iw_cost_channel_id,cfg.iw_cost_analytic_id)
                if cfg.company_id.inventory_valuation!='real_time' or cfg.company_id.cost_method!='fifo':
                    raise ValidationError(_('POS cost routing requires Perpetual (at invoicing) and FIFO.'))

class PosSession(models.Model):
    _inherit='pos.session'
    iw_cost_channel_enabled=fields.Boolean(copy=False,readonly=True,default=False)
    iw_cost_channel_id=fields.Many2one('x_sales_channel',copy=False,readonly=True,ondelete='restrict')
    iw_cost_analytic_id=fields.Many2one('account.analytic.account',copy=False,readonly=True,ondelete='restrict',check_company=True)

    @api.model_create_multi
    def create(self, vals_list):
        prepared=[]
        for vals in vals_list:
            if set(MAP_FIELDS).intersection(vals) or any('default_'+n in self.env.context for n in MAP_FIELDS):
                raise AccessError(_('Session cost routing is captured from its POS configuration.'))
            config_id=vals.get('config_id') or self.env.context.get('default_config_id')
            cfg=self.env['pos.config'].browse(config_id).exists()
            if not cfg:
                raise ValidationError(_('POS configuration is required for session cost routing.'))
            cfg.ensure_one()
            # Native access to the POS config is not enlarged by this operation.
            prepared.append(dict(vals,iw_cost_channel_enabled=cfg.iw_cost_channel_enabled,
                iw_cost_channel_id=cfg.iw_cost_channel_id.id if cfg.iw_cost_channel_enabled else False,
                iw_cost_analytic_id=cfg.iw_cost_analytic_id.id if cfg.iw_cost_channel_enabled else False))
        return super().create(prepared)

    def write(self, vals):
        if set(MAP_FIELDS).intersection(vals):
            raise AccessError(_('The original POS session cost routing is immutable.'))
        return super().write(vals)

    def _iw_validate_enabled_routing(self, orders):
        self.ensure_one()
        _assert_account(self.company_id,self.iw_cost_channel_id,self.iw_cost_analytic_id)
        if self.company_id.inventory_valuation!='real_time' or self.company_id.cost_method!='fifo':
            raise UserError(_('POS cost routing only supports the approved Perpetual/FIFO configuration.'))
        for line in orders.lines.filtered(lambda l:l.qty<0):
            orig=line.refunded_orderline_id
            if not orig or not orig.order_id.session_id.iw_cost_channel_enabled or (
                orig.order_id.session_id.iw_cost_channel_id!=self.iw_cost_channel_id or
                orig.order_id.session_id.iw_cost_analytic_id!=self.iw_cost_analytic_id or
                orig.order_id.company_id!=self.company_id
            ):
                raise UserError(_('Refund cost routing must match the original mapped sale. Review this refund before closing.'))

    def _prepare_session_move_vals(self, orders):
        vals = super()._prepare_session_move_vals(orders)
        self.ensure_one()
        if not self.iw_cost_channel_enabled:
            return vals
        self._iw_validate_enabled_routing(orders)
        reference = 'pos_session_refunds_id' if vals.get('move_type') == 'out_refund' else 'pos_session_sales_id'
        if not orders or any(o.session_id != self or o.company_id != self.company_id for o in orders):
            raise ValidationError(_('POS accounting move source does not match the captured session.'))
        if vals.get(reference) != self.id or vals.get('company_id') != self.company_id.id:
            raise ValidationError(_('POS accounting move does not match the captured session and company.'))
        channel = self.iw_cost_channel_id.id
        if not channel or vals.get('x_sales_channel_id') not in (False, None, channel):
            raise ValidationError(_('POS accounting move Sales Channel conflicts with captured routing.'))
        vals['x_sales_channel_id'] = channel
        return vals

    def _prepare_session_closing_extra_line_commands(self, orders, refund, payments=[]):
        native=super()._prepare_session_closing_extra_line_commands(orders,refund,payments)
        self.ensure_one()
        if not self.iw_cost_channel_enabled:
            return native
        self._iw_validate_enabled_routing(orders)
        pickings=self.picking_ids.filtered(lambda p:not p.pos_order_id)|orders.filtered(lambda o:not o.shipping_date).picking_ids
        moves=self.env['stock.move'].sudo().search([('picking_id','in',pickings.ids),
            ('product_id.valuation','=','real_time'),('product_id.is_storable','=',True)])
        currency=self.company_id.currency_id
        def key(name,acc,qty,bal,amount,partner):
            return (name,acc,round(qty,8),currency.round(bal),currency.round(amount),partner or False)
        def command_key(cmd):
            if cmd[0]!=Command.CREATE:
                return None
            v=cmd[2]
            if not all(n in v for n in ('name','account_id','quantity','balance','amount_currency')):
                return None
            return key(v['name'],v['account_id'],v['quantity'],v['balance'],v['amount_currency'],v.get('partner_id'))
        expected=Counter()
        for move in moves:
            if move.company_id!=self.company_id or move.state!='done' or move.product_id.cost_method!='fifo':
                raise UserError(_('Only completed company FIFO stock moves may be attributed; review the stock transfer.'))
            acc=move.with_company(move.company_id).product_id._get_product_accounts()
            expense=acc['expense'];valuation=acc['stock_valuation']
            if move.picking_id.pos_order_id.fiscal_position_id:
                expense=move.picking_id.pos_order_id.fiscal_position_id.map_account(expense)
            if not expense or not valuation or expense==valuation or not expense.account_type.startswith('expense'):
                raise UserError(_('Unexpected native POS expense/valuation accounts; review before posting.'))
            qty=move.uom_id._compute_quantity(move.product_uom_qty,move.product_id.uom_id,round=False)
            if move._is_in():
                qty*=-1
            # Actual posted FIFO move value, not POS total_cost or standard_price.
            cost=-move.value
            name=move.product_id.display_name
            partner=self.config_id.default_partner_id.id
            expected[(key(name,expense.id,qty,cost,cost,partner),key(name,valuation.id,-qty,-cost,-cost,partner))]+=1
        matches=[]
        for i in range(len(native)-1):
            candidate=(command_key(native[i]),command_key(native[i+1]))
            if candidate in expected:
                matches.append((i,candidate))
        if Counter(k for _,k in matches)!=expected or any(b[0]==a[0]+1 for a,b in zip(matches,matches[1:])):
            raise UserError(_('Native POS costs do not exactly match completed FIFO stock movements. No analytic allocation was applied.'))
        result=list(native)
        distribution={str(self.iw_cost_analytic_id.id):100.0}
        for i,_ in matches:
            vals=dict(native[i][2])
            if vals.get('analytic_distribution') and vals['analytic_distribution']!=distribution:
                raise UserError(_('Conflicting existing analytic allocation on native cost; review before posting.'))
            vals['analytic_distribution']=distribution
            result[i]=Command.create(vals)
        return result

    def _create_partial_reversal_move_from_session_closing(self, order):
        # Distinct V20 reversal hook is not yet covered; do not silently create
        # an unallocated cost entry or manufacture a second journal entry.
        if self.iw_cost_channel_enabled:
            raise UserError(_('Mapped partial reversal requires separate cost reconciliation before closing.'))
        return super()._create_partial_reversal_move_from_session_closing(order)

class StockPicking(models.Model):
    _inherit='stock.picking'

    def _prepare_stock_move_vals(self, first_line, order_lines):
        vals=super()._prepare_stock_move_vals(first_line,order_lines)
        sessions=order_lines.order_id.session_id
        if not sessions.filtered('iw_cost_channel_enabled') or not order_lines.filtered(lambda l:l.qty<0):
            return vals
        # REVIEW ONLY: single original POS line, one untracked FIFO move.
        # Permit bounded linked partial returns only when native cumulative value reconciles.
        if len(sessions)!=1 or any(l.qty>=0 for l in order_lines):
            raise UserError(_('Mixed mapped POS return requires review before stock validation.'))
        session=sessions.ensure_one()
        session._iw_validate_enabled_routing(order_lines.order_id)
        original_lines=order_lines.refunded_orderline_id
        if len(order_lines)!=1 or len(original_lines)!=1 or bool(first_line.product_id.tracking):
            raise UserError(_('Only single-original-line, untracked FIFO returns are supported by this candidate.'))
        original=original_lines.ensure_one()
        moves=original.order_id.picking_ids.move_ids.filtered(lambda m:
            m.state=='done' and m.product_id==first_line.product_id and m.company_id==session.company_id and m._is_out())
        if len(moves)!=1:
            raise UserError(_('A unique original completed POS outbound stock move is required.'))
        move=moves.ensure_one()
        # Lock the original move and recheck linked returns to reject repeated full returns.
        self.env.cr.execute('SELECT id FROM stock_move WHERE id=%s FOR UPDATE',(move.id,))
        previous=self.env['stock.move'].sudo().search([('origin_returned_move_id','=',move.id),('state','!=','cancel')])
        unit=first_line.product_id.uom_id
        qty=vals['product_uom_qty']
        if (unit.compare(qty,0)<=0
                or unit.compare(original.qty,move._get_valued_qty())!=0
                or unit.compare(qty,original.qty)>0
                or original.product_id!=first_line.product_id
                or move.product_id.cost_method!='fifo'
                or unit.compare(qty,-first_line.qty)!=0
                or vals.get('product_uom') not in (None,False,unit.id)):
            raise UserError(_('Ambiguous or excess mapped FIFO returns require separate reconciliation.'))
        # Only completed and traceable returns of this exact original order line.
        # Never count an unrelated/manual return as an authorized POS refund.
        for prior in previous:
            prior_order=prior.picking_id.pos_order_id
            prior_session=prior_order.session_id
            prior_lines=prior_order.lines.filtered(lambda l:l.refunded_orderline_id==original and l.qty<0)
            if (prior.state!='done' or not prior._is_in() or prior.company_id!=session.company_id
                    or prior.product_id!=first_line.product_id or prior.value<0
                    or not prior_order or len(prior_lines)!=1 or prior_session.state!='closed'
                    or not prior_session.iw_cost_channel_enabled
                    or prior_session.iw_cost_channel_id!=session.iw_cost_channel_id
                    or prior_session.iw_cost_analytic_id!=session.iw_cost_analytic_id
                    or unit.compare(-prior_lines.qty,prior._get_valued_qty())!=0):
                raise UserError(_('Prior linked return is not an auditable closed mapped POS return.'))
        prior_qty=sum(m._get_valued_qty() for m in previous)
        prior_value=sum(previous.mapped('value'))
        source_value=abs(move.value)
        currency=session.company_id.currency_id
        predicted=currency.round(source_value*qty/move._get_valued_qty())
        cumulative=prior_qty+qty
        if (unit.compare(cumulative,original.qty)>0
                or currency.compare_amounts(prior_value+predicted,source_value)>0):
            raise UserError(_('Cumulative POS return exceeds the original quantity or value.'))
        # A complete native return must consume the exact original cent value.
        # No manual GL or stock valuation adjustment: hold rounding residual.
        if unit.compare(cumulative,original.qty)==0 and not currency.is_zero(prior_value+predicted-source_value):
            raise UserError(_('Final partial return has a native FIFO rounding residual; finance review is required.'))
        if vals.get('origin_returned_move_id') not in (None,False,move.id):
            raise UserError(_('Conflicting original stock return link.'))
        # Native stock_account _get_value_from_returns uses the original
        # move value and valued quantity; do not set a price or post a journal.
        vals['origin_returned_move_id']=move.id
        return vals
