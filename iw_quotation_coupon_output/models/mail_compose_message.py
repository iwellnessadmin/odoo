from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
from json import dumps

from odoo import api, models
from odoo.exceptions import UserError
from odoo.tools import html_sanitize
from odoo.tools.misc import hmac

from .quote_dispatch import dispatch_targets, quotation_dispatch


@dataclass
class QuotationPdfCapture:
    composer: object
    order_id: int
    digest: str | None = None


_pdf_capture = ContextVar('iw_quotation_pdf_capture', default=None)
_quotation_reports = {'sale.report_saleorder', 'sale.report_saleorder_pro_forma'}


class MailComposeMessage(models.TransientModel):
    _inherit = 'mail.compose.message'

    def _iw_quote_orders(self):
        self.ensure_one()
        orders = self.env['sale.order']
        if self.model != orders._name:
            return orders
        if self.res_domain:
            orders = orders.search(self._evaluate_res_domain())
        else:
            orders = orders.browse(self._evaluate_res_ids())
        orders.check_access('read')
        return orders.filtered(lambda order: order.state in ('draft', 'sent') and not (
            'website_id' in order._fields and order.website_id
        ))

    def _iw_native_quotation_report(self):
        self.ensure_one()
        reports = self.template_id.report_template_ids
        if (
            self.model == 'sale.order' and self.template_id.model == 'sale.order'
            and self.composition_mode == 'comment' and not self.res_domain
            and len(reports) == 1 and reports.model == 'sale.order'
            and reports.report_name in _quotation_reports and not reports.attachment
        ):
            return reports
        return self.env['ir.actions.report']

    def _iw_quotation_signature(self, order, report, attachment, payload_digest):
        self.ensure_one()
        cards = order._iw_selected_coupons()
        lines = order.order_line
        promotion_cards = lines.coupon_id - cards if cards else cards
        cards |= promotion_cards
        programs = cards.program_id

        def revisions(records):
            return [(record.id, str(record.write_date or '')) for record in records.sorted('id')]

        line_values = [
            (line.id, line.product_id.id, line.name, line.display_type, line.sequence,
             line.product_uom_id.id, line.product_uom_qty, line.price_unit, line.discount,
             sorted(line.tax_ids.ids), line.coupon_id.id, line.reward_id.id)
            for line in lines
        ]
        data = [
            revisions(order), order.state, order.amount_untaxed, order.amount_tax, order.amount_total,
            order.name, order.note, str(order.validity_date or ''), order.client_order_ref,
            revisions(lines), line_values, revisions(lines.product_id), revisions(lines.tax_ids),
            revisions(order.partner_id | order.partner_invoice_id | order.partner_shipping_id),
            revisions(order.company_id), revisions(order.pricelist_id), revisions(order.currency_id),
            revisions(order.fiscal_position_id), revisions(order.payment_term_id),
            revisions(cards), revisions(programs), revisions(programs.rule_ids), revisions(lines.reward_id),
            revisions(self.template_id), revisions(report), report.report_name,
            revisions(report.paperformat_id), revisions(self.env.ref(report.report_name).sudo()),
            order._get_lang(), attachment.id, payload_digest,
        ]
        if promotion_cards:
            promotion_rules = promotion_cards.program_id.rule_ids.sorted('id')
            data.append([
                [(card.id, card.active, card.points, card.partner_id.id, str(card.expiration_date or ''))
                 for card in promotion_cards.sorted('id')],
                [(rule.id, rule.mode, rule.minimum_qty, rule.minimum_amount,
                  rule.minimum_amount_tax_mode, rule.reward_point_amount, rule.reward_point_mode,
                  sorted(rule.product_ids.ids))
                 for rule in promotion_rules],
            ])
        canonical = dumps(data, ensure_ascii=False, separators=(',', ':'))
        return hmac(self.env(su=True), 'iw-quotation-coupon-output/v2', canonical)

    @api.depends('composition_mode', 'model', 'res_domain', 'res_ids', 'template_id')
    def _compute_attachment_ids(self):
        for wizard in self:
            report = wizard._iw_native_quotation_report()
            as_actor = wizard.with_user(wizard.env.uid)
            order = as_actor._iw_quote_orders() if report else self.env['sale.order']
            if len(order) != 1:
                super(MailComposeMessage, wizard)._compute_attachment_ids()
                continue

            order._iw_check_coupon_quote_output()
            capture = QuotationPdfCapture(wizard, order.id)
            token = _pdf_capture.set(capture)
            try:
                super(MailComposeMessage, wizard)._compute_attachment_ids()
            finally:
                _pdf_capture.reset(token)

            if not capture.digest:
                continue
            pdfs = wizard.attachment_ids.filtered(lambda attachment: attachment.mimetype == 'application/pdf')
            if len(pdfs) != 1 or pdfs.res_model != self._name or pdfs.res_id:
                continue
            raw = bytes(pdfs.with_context(bin_size=False, bin_size_raw=False).raw or b'')
            if raw and sha256(raw).hexdigest() == capture.digest:
                signature = wizard._iw_quotation_signature(order, report, pdfs, capture.digest)
                pdfs._iw_sign_generated_quotation(signature)

    def _generate_template_for_composer(self, res_ids, render_fields, allow_suggested=False,
                                        find_or_create_partners=True):
        result = super()._generate_template_for_composer(
            res_ids, render_fields, allow_suggested=allow_suggested,
            find_or_create_partners=find_or_create_partners,
        )
        capture = _pdf_capture.get()
        if capture and self == capture.composer and res_ids == [capture.order_id] and 'attachments' in render_fields:
            attachments = result[capture.order_id].get('attachments', [])
            if len(attachments) == 1:
                raw = bytes(attachments[0][1])
                if raw.startswith(b'%PDF-'):
                    capture.digest = sha256(raw).hexdigest()
        return result

    def _iw_check_quote_composers(self, scheduled=False):
        targets = {}
        for wizard in self:
            signed = wizard.attachment_ids.filtered('iw_quotation_signature')
            reason = self.env._('Open a fresh quotation composer. Its current message and PDF must be verified.')
            if wizard.model != 'sale.order':
                if signed:
                    raise UserError(reason)
                continue
            report = wizard._iw_native_quotation_report()
            template_has_quote = any(item.model == 'sale.order' for item in wizard.template_id.report_template_ids)
            pdfs = wizard.attachment_ids.filtered(lambda attachment: attachment.mimetype == 'application/pdf')
            orders = wizard._iw_quote_orders()
            coupon_orders = orders.filtered(lambda order: order._iw_selected_coupons())
            if not orders:
                if signed:
                    raise UserError(reason)
                continue
            order = orders[:1]
            known_ordinary = all(item._iw_is_ordinary_quotation() for item in orders)
            if wizard.composition_mode == 'mass_mail':
                if scheduled or wizard.res_domain or not known_ordinary or pdfs or signed:
                    order._iw_quote_review_required(reason)
                # The native composer renders separate report attachments for each
                # order. Pre-attached PDFs cannot establish the correct mapping.
                targets.update(dispatch_targets(orders, wizard.env.uid))
                continue
            if not (template_has_quote or pdfs or signed or report):
                if not known_ordinary:
                    order._iw_quote_review_required(reason)
                targets.update(dispatch_targets(orders, wizard.env.uid))
                continue
            if (len(orders) != 1 or (scheduled and not known_ordinary)
                    or not report or len(pdfs) != 1 or signed != pdfs):
                order._iw_quote_review_required(reason)
            order._iw_check_coupon_quote_output()
            order._iw_lock_coupon_input(pdfs)
            raw = bytes(pdfs.with_context(bin_size=False, bin_size_raw=False).raw or b'')
            if not raw or not raw.startswith(b'%PDF-'):
                order._iw_quote_review_required(reason)
            signature = wizard._iw_quotation_signature(order, report, pdfs, sha256(raw).hexdigest())
            if not compare_digest(signature, pdfs.iw_quotation_signature):
                order._iw_quote_review_required(reason)
            if coupon_orders:
                native = self.new({
                    'composition_mode': wizard.composition_mode,
                    'model': wizard.model,
                    'res_ids': repr(order.ids),
                    'template_id': wizard.template_id.id,
                    'subtype_is_log': wizard.subtype_is_log,
                })
                native._set_value_from_template('body_html', 'body')
                if not native.body or html_sanitize(native.body) != html_sanitize(wizard.body or ''):
                    order._iw_quote_review_required(self.env._('The quotation email body has changed. Reopen the composer.'))
            targets.update(dispatch_targets(orders, wizard.env.uid))
        return targets

    def _action_send_mail(self, auto_commit=False):
        with quotation_dispatch(self._iw_check_quote_composers()):
            return super()._action_send_mail(auto_commit=auto_commit)

    def _action_schedule_message(self):
        with quotation_dispatch(self._iw_check_quote_composers(scheduled=True)):
            return super()._action_schedule_message()
