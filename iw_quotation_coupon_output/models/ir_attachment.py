from odoo import api, fields, models
from odoo.exceptions import AccessError


class IrAttachment(models.Model):
    _inherit = 'ir.attachment'

    iw_quotation_signature = fields.Char(readonly=True, copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        if any('iw_quotation_signature' in vals for vals in vals_list):
            raise AccessError(self.env._('Quotation attachment versions are set by the quotation composer.'))
        return super(IrAttachment, self.with_context(default_iw_quotation_signature=False)).create(vals_list)

    def write(self, vals):
        if 'iw_quotation_signature' in vals:
            raise AccessError(self.env._('Quotation attachment versions are set by the quotation composer.'))
        return super().write(vals)

    def _iw_sign_generated_quotation(self, signature):
        self.ensure_one()
        return super().write({'iw_quotation_signature': signature})
