"""Candidate C37: authenticated private dashboard detail without new ACLs."""
from datetime import datetime
from zoneinfo import ZoneInfo
from odoo import models, _
from odoo.exceptions import AccessError, UserError
class SpreadsheetDashboard(models.Model):
    _inherit = 'spreadsheet.dashboard'

    def iw_ds_detail_available(self):
        """Visibility hint, not an authorization grant."""
        self.ensure_one()
        try:
            self.check_access('read')
            cfg = self.sudo()
            if not cfg.iw_ds_enabled or self.env.uid not in cfg.iw_ds_manager_ids.ids:
                return False
            # Reuse the actual dashboard's original authenticated company and role checks.
            payload = self._iw_ds_payload()
            return not payload['unresolved']
        except (AccessError, UserError):
            return False

    def action_iw_team_revenue_drilldown(self):
        self.ensure_one()
        payload=self._iw_ds_payload()  # original authenticated caller/ACL/company/role/currency checks
        cfg=self.sudo()
        company=cfg.iw_ds_company_id
        if self.env.uid not in cfg.iw_ds_manager_ids.ids:
            raise AccessError("Transaction detail requires a configured manager and existing invoice access.")
        if payload['unresolved']:
            raise UserError("Unresolved transactions: drill-down not available.")
        today=datetime.now(ZoneInfo("Asia/Hong_Kong")).date()
        month=today.replace(day=1)
        domain=[('company_id','=',company.id),('x_sales_channel_id','=',cfg.iw_ds_channel_id.id),
                ('state','=','posted'),('move_type','in',['out_invoice','out_refund']),
                ('invoice_date','>=',month),('invoice_date','<=',today)]
        native=self.env['account.move'].with_context({},allowed_company_ids=[company.id],active_test=False,prefetch_fields=False)
        # Match the bounded source census internally; do not return any elevated row IDs.
        expected=native.sudo().search(domain,order='id',limit=10001)
        if len(expected)>10000:
            raise UserError("Report limit exceeded.")
        rows=native.search(domain,order='id',limit=10001)
        if rows.ids!=expected.ids:
            raise AccessError("Complete native invoice access is required for transaction detail.")
        members=set(cfg.iw_ds_team_id.member_ids.filtered(lambda u:u.active and not u.share).ids)
        selected=native.browse()
        for move in rows:
            source=self._iw_ds_source_order(move,company.id)
            if not source:
                raise UserError("Unresolved source order.")
            source.check_access('read')
            attribution_move=move if move.move_type=='out_invoice' else move.reversed_entry_id
            frozen=attribution_move._iw_attribution_snapshot() if attribution_move else False
            owner,creator=(frozen.owner_id.id,frozen.creator_id.id) if frozen and source in frozen.order_ids else (source.user_id.id,source.iw_order_creator_id.id)
            if not owner or not creator:
                raise UserError("Unresolved attribution.")
            if owner in members:
                selected |= move
        if not company.currency_id.is_zero(sum(selected.mapped('amount_untaxed_signed'))-float(payload['team_total'])):
            raise UserError("Transaction details do not reconcile to dashboard total.")
        # Standard list/form uses current user record rules; no action sudo.
        return {'type':'ir.actions.act_window','name':'Channel Team Posted Revenue','res_model':'account.move',
                'view_mode':'list,form','views':[(self.env.ref('iw_cfg_c37_dashboard_drilldown.view_posted_revenue_detail_list').id,'list'),
                     (self.env.ref('iw_cfg_c37_dashboard_drilldown.view_posted_revenue_detail_form').id,'form')],'target':'current',
                'domain':domain+[('id','in',selected.ids)],'context':{'allowed_company_ids':[company.id]}}
