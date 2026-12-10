from odoo import http
from odoo.addons.sale.controllers.portal import CustomerPortal as SaleCustomerPortal
from odoo.exceptions import AccessError, MissingError, UserError
from odoo.http import request


class CustomerPortal(SaleCustomerPortal):

    @http.route()
    def portal_order_page(self, order_id, report_type=None, access_token=None, **kwargs):
        try:
            order = self._document_check_access('sale.order', order_id, access_token=access_token)
        except (AccessError, MissingError):
            return super().portal_order_page(order_id, report_type=report_type, access_token=access_token, **kwargs)
        try:
            order._iw_check_coupon_quote_output()
        except (AccessError, UserError):
            return request.not_found()
        return super().portal_order_page(order_id, report_type=report_type, access_token=access_token, **kwargs)
