from odoo import fields, models


class AccountAnalyticLine(models.Model):
    _inherit = "account.analytic.line"

    # Only the display string changes; the native field's comodel,
    # compute/store/compute_sudo and other field semantics are inherited.
    department_id = fields.Many2one(string="HR Department")
