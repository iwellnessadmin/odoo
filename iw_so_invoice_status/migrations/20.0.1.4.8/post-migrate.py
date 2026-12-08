from lxml import etree
from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    view = env["ir.ui.view"].browse(3032).exists()
    if not view or view.model != "sale.order":
        return
    root = etree.fromstring(view.arch_db.encode())
    fields = root.xpath(".//field[@name='x_delivery_method']")
    if len(fields) != 1:
        raise ValueError("Expected one Delivery Method field in the iWellness order form.")
    fields[0].set(
        "readonly",
        "locked or (state not in ['draft', 'sent'] and not iw_can_amend_delivery_method)",
    )
    view.arch_db = etree.tostring(root, encoding="unicode")
