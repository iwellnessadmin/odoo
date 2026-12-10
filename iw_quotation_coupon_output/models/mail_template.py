from odoo import models

from .quote_dispatch import dispatch_targets, quotation_dispatch


class MailTemplate(models.Model):
    _inherit = 'mail.template'

    def send_mail_batch(self, res_ids, force_send=False, raise_exception=False, email_values=None,
                        email_layout_xmlid=False):
        if self.model == 'sale.order' and any(report.model == 'sale.order' for report in self.report_template_ids):
            orders = self.env['sale.order'].browse(res_ids).filtered(
                lambda order: order.state in ('draft', 'sent')
                and not ('website_id' in order._fields and order.website_id)
            )
            orders.check_access('read')
            has_unverified_document = (
                'attachment_ids' in (email_values or {})
                or any(attachment.iw_quotation_signature or attachment.mimetype == 'application/pdf'
                       for attachment in self.attachment_ids)
            )
            for order in orders:
                if has_unverified_document or not order._iw_is_ordinary_quotation():
                    order._iw_quote_review_required(self.env._('Open a new Sales quotation composer before sending.'))
            with quotation_dispatch(dispatch_targets(orders, self.env.uid)):
                return super().send_mail_batch(
                    res_ids, force_send=force_send, raise_exception=raise_exception,
                    email_values=email_values, email_layout_xmlid=email_layout_xmlid,
                )
        return super().send_mail_batch(
            res_ids, force_send=force_send, raise_exception=raise_exception,
            email_values=email_values, email_layout_xmlid=email_layout_xmlid,
        )
