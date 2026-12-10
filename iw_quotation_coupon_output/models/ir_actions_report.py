from odoo import models


class IrActionsReport(models.Model):
    _inherit = 'ir.actions.report'

    def _iw_check_quotation_report(self, report_ref, ids):
        report = self._get_report(report_ref)
        if report.model != 'sale.order' or not ids:
            return
        orders = self.env['sale.order'].browse([ids] if isinstance(ids, int) else ids)
        orders.check_access('read')
        for order in orders:
            if not order._iw_selected_coupons():
                continue
            if report.report_name not in ('sale.report_saleorder', 'sale.report_saleorder_pro_forma') or report.attachment:
                order._iw_quote_review_required(self.env._('This report cannot verify a fresh quotation version.'))
            order._iw_check_one_coupon_quote()

    def _pre_render_qweb_pdf(self, report_ref, res_ids=None, data=None):
        self._iw_check_quotation_report(report_ref, res_ids)
        return super()._pre_render_qweb_pdf(report_ref, res_ids=res_ids, data=data)

    def _render_qweb_html(self, report_ref, docids, data=None):
        self._iw_check_quotation_report(report_ref, docids)
        return super()._render_qweb_html(report_ref, docids, data=data)

    def _render_qweb_text(self, report_ref, docids, data=None):
        self._iw_check_quotation_report(report_ref, docids)
        return super()._render_qweb_text(report_ref, docids, data=data)
