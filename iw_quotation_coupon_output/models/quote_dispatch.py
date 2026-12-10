from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
from hmac import compare_digest
from json import dumps

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools.misc import hmac


_PROOF = 'iw_quote_dispatch_proof'
_dispatch_targets = ContextVar('iw_quote_dispatch_targets', default={})


@contextmanager
def quotation_dispatch(targets):
    token = _dispatch_targets.set(targets)
    try:
        yield
    finally:
        _dispatch_targets.reset(token)


def dispatch_targets(orders, actor_id):
    return {order.id: (actor_id, order._iw_dispatch_snapshot()) for order in orders}


def _digest(value):
    return sha256(dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def _attachment_versions(attachments):
    return [
        (attachment.id, attachment.name, attachment.mimetype,
         sha256(bytes(attachment.with_context(bin_size=False, bin_size_raw=False).raw or b'')).hexdigest())
        for attachment in attachments.sudo().sorted('id')
    ]


class SaleOrderDispatch(models.Model):
    _inherit = 'sale.order'

    def _iw_dispatch_snapshot(self):
        self.ensure_one()
        self.check_access('read')
        if self.state not in ('draft', 'sent'):
            self._iw_quote_review_required(self.env._('This quotation is no longer open.'))
        self._iw_lock_coupon_input(self)
        lines = self.order_line
        self._iw_lock_coupon_input(lines)
        for records in (
            self.partner_id | self.partner_invoice_id | self.partner_shipping_id,
            self.company_id, self.pricelist_id, self.currency_id, self.payment_term_id, self.fiscal_position_id,
            lines.product_id, lines.tax_ids,
        ):
            self._iw_lock_coupon_input(records)
        self._iw_check_coupon_quote_output()
        # Native quotation dispatch may set draft -> sent. The commercial content
        # and provenance must still match the approved output.
        revisions = [
            (record._name, record.id, record.write_date)
            for records in (
                self.partner_id | self.partner_invoice_id | self.partner_shipping_id,
                self.company_id, self.pricelist_id, self.currency_id,
                self.payment_term_id, self.fiscal_position_id, lines.product_id, lines.tax_ids,
            )
            for record in records.sorted('id')
        ]
        return _digest([
            self.id, self.company_id.id, self.iw_quote_coupon_provenance, self.iw_quote_dispatch_revision,
            self.name, self.date_order, self.validity_date, self.note, self.client_order_ref,
            self.partner_id.id, self.partner_invoice_id.id, self.partner_shipping_id.id,
            self.pricelist_id.id, self.currency_id.id, self.payment_term_id.id,
            self.fiscal_position_id.id, self.amount_untaxed, self.amount_tax, self.amount_total,
            sorted(self.applied_coupon_ids.ids), revisions,
            [
                (line.id, line.product_id.id, line.name, line.display_type, line.sequence,
                 line.product_uom_id.id, line.product_uom_qty, line.price_unit, line.discount,
                 sorted(line.tax_ids.ids), line.reward_id.id, line.coupon_id.id)
                for line in lines
            ],
        ])


class QuotationDispatchProof(models.AbstractModel):
    _name = 'iw.quotation.dispatch.proof'
    _description = 'Private Quotation Dispatch Proof'

    def _iw_check_proof_input(self, vals_list):
        if any(_PROOF in vals for vals in vals_list):
            raise AccessError(self.env._('Quotation dispatch evidence is set by the server.'))

    def _iw_make_dispatch_proof(self):
        self.ensure_one()
        target = _dispatch_targets.get().get(self.res_id) if self.model == 'sale.order' else None
        if not target:
            return False
        actor, snapshot = target
        return self._iw_dispatch_proof_value(actor, snapshot)

    def _iw_dispatch_proof_value(self, actor, snapshot):
        payload = _digest([self._name, self.id, self.model, self.res_id, actor, snapshot, self._iw_payload()])
        signature = hmac(self.env(su=True), 'iw-quotation-dispatch/v1', payload)
        return f'{actor}:{signature}'

    def _iw_validate_dispatch_proof(self):
        self.ensure_one()
        proof = self.sudo().iw_quote_dispatch_proof
        actor, separator, signature = (proof or '').partition(':')
        if self.model != 'sale.order' or not separator or not actor.isascii() or not actor.isdigit():
            raise UserError(self.env._('This quotation needs fresh dispatch verification.'))
        user = self.env['res.users'].sudo().browse(int(actor)).exists()
        order = self.env['sale.order'].with_user(user).browse(self.res_id).exists() if user and user.active else False
        if not order:
            raise UserError(self.env._('The quotation author or source is unavailable.'))
        order._iw_lock_coupon_input(self.sudo())
        message = getattr(self, 'mail_message_id', False)
        if message:
            order._iw_lock_coupon_input(message.sudo())
        order._iw_lock_coupon_input(self.attachment_ids.sudo())
        order._iw_lock_coupon_input(self._iw_dispatch_partners().sudo())
        snapshot = order._iw_dispatch_snapshot()
        expected = self._iw_dispatch_proof_value(user.id, snapshot)
        if not signature or not compare_digest(proof, expected):
            raise UserError(self.env._('The quotation or dispatch payload has changed.'))
        return {order.id: (user.id, snapshot)}

    def _iw_current_quotation(self):
        if self.model != 'sale.order' or not self.res_id:
            return False
        order = self.env['sale.order'].sudo().browse(self.res_id).exists()
        return order and order.state in ('draft', 'sent') and not (
            'website_id' in order._fields and order.website_id
        )

    def _iw_has_signed_attachment(self):
        return bool(self.attachment_ids.sudo().filtered('iw_quotation_signature'))

    def _iw_recipient_versions(self):
        return [
            (partner.id, partner.write_date, partner.name, partner.email)
            for partner in self._iw_dispatch_partners().sudo().sorted('id')
        ]


class ScheduledQuotation(models.Model):
    _name = 'mail.scheduled.message'
    _inherit = ['mail.scheduled.message', 'iw.quotation.dispatch.proof']

    iw_quote_dispatch_proof = fields.Char(readonly=True, copy=False, groups='base.group_system')

    @api.model_create_multi
    def create(self, vals_list):
        self._iw_check_proof_input(vals_list)
        rows = super(ScheduledQuotation, self.with_context(default_iw_quote_dispatch_proof=False)).create(vals_list)
        for row in rows:
            if proof := row._iw_make_dispatch_proof():
                super(ScheduledQuotation, row.sudo()).write({_PROOF: proof})
        return rows

    def write(self, vals):
        self._iw_check_proof_input([vals])
        return super().write(vals)

    def _iw_payload(self):
        return [
            str(self.body or ''), self.subject, self.author_id.id,
            sorted(self.partner_ids.ids), sorted(self.partner_cc_ids.ids),
            self.notification_parameters, self.send_context, self.scheduled_date,
            self.composition_comment_option, self.is_note, _attachment_versions(self.attachment_ids),
            self._iw_recipient_versions(),
        ]

    def _iw_dispatch_partners(self):
        return self.partner_ids | self.partner_cc_ids

    def _post_message_send(self, record):
        if self.sudo().iw_quote_dispatch_proof or self._iw_has_signed_attachment() or self._iw_current_quotation():
            with quotation_dispatch(self._iw_validate_dispatch_proof()):
                return super()._post_message_send(record)
        return super()._post_message_send(record)


class QueuedQuotation(models.Model):
    _name = 'mail.mail'
    _inherit = ['mail.mail', 'iw.quotation.dispatch.proof']

    iw_quote_dispatch_proof = fields.Char(readonly=True, copy=False, groups='base.group_system')

    @api.model_create_multi
    def create(self, vals_list):
        self._iw_check_proof_input(vals_list)
        rows = super(QueuedQuotation, self.with_context(default_iw_quote_dispatch_proof=False)).create(vals_list)
        for row in rows:
            if proof := row._iw_make_dispatch_proof():
                super(QueuedQuotation, row.sudo()).write({_PROOF: proof})
        return rows

    def write(self, vals):
        self._iw_check_proof_input([vals])
        return super().write(vals)

    def _iw_payload(self):
        return [
            str(self.body_html or ''), self.subject, self.email_from, self.email_to,
            self.email_cc, sorted(self.recipient_ids.ids), self.mail_server_id.id,
            _attachment_versions(self.attachment_ids), self._iw_recipient_versions(),
        ]

    def _iw_dispatch_partners(self):
        return self.recipient_ids

    def _iw_is_guarded_dispatch(self):
        return self.sudo().iw_quote_dispatch_proof or self._iw_has_signed_attachment() or (
            self._iw_current_quotation()
            and any(attachment.mimetype == 'application/pdf' for attachment in self.attachment_ids.sudo())
        )

    def _send(self, *args, **kwargs):
        if not any(mail._iw_is_guarded_dispatch() for mail in self):
            return super()._send(*args, **kwargs)
        # Native mail may commit after each row. Validate each protected row
        # immediately before its own native dispatch, while the locks are held.
        for mail in self:
            if mail._iw_is_guarded_dispatch():
                if mail.state in ('sent', 'cancel'):
                    continue
                try:
                    mail._iw_validate_dispatch_proof()
                except (AccessError, UserError) as error:
                    mail.sudo().write({'state': 'exception', 'failure_reason': str(error)})
                    continue
            super(QueuedQuotation, mail)._send(*args, **kwargs)
        return True
