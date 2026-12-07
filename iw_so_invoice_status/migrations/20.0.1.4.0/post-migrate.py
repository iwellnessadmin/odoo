from lxml import etree
from odoo import api, SUPERUSER_ID


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    views = env["ir.ui.view"].search([
        ("model", "=", "sale.order"), ("active", "=", True),
        ("arch_db", "ilike", "create_uid"),
    ])
    for view in views:
        root = etree.fromstring(view.arch_db.encode())
        nodes = root.xpath(".//field[@name='create_uid'][@string='Order Creator']")
        for node in nodes:
            node.set("name", "iw_order_creator_id")
            node.set("readonly", "0")
            node.set("options", "{'no_create': True, 'no_create_edit': True, 'no_open': True}")
        if nodes:
            view.write({"arch_db": etree.tostring(root, encoding="unicode")})
