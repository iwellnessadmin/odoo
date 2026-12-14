from lxml import etree
from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    view = env["ir.ui.view"].browse(2955).exists()
    if not view or view.model != "sale.order" or view.name != "Odoo Studio: sale.order.form customization":
        return
    root = etree.fromstring(view.arch_db.encode())
    nodes = root.xpath(".//field[@name='iw_order_creator_id']")
    if len(nodes) != 1:
        raise ValueError("Expected one Order Creator field in the iWellness sales order form.")
    nodes[0].set("readonly", "1")
    nodes[0].set("widget", "iw_order_creator")
    view.arch_db = etree.tostring(root, encoding="unicode")
