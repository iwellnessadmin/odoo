from copy import deepcopy

from lxml import etree
from odoo import SUPERUSER_ID, api


CREATOR = "iw_order_creator_id"
MANAGER = "sales_team.group_sale_manager"
VIEWS = {
    2955: ("form", "Odoo Studio: sale.order.form customization"),
    3192: ("list", "FW02-A My Quotations"),
    3193: ("list", "FW02 Confirmed Sales Orders"),
}


def _update_creator_view(root, view_type):
    nodes = root.xpath(".//field[@name=$name]", name=CREATOR)
    if view_type == "list":
        for node in nodes:
            node.set("readonly", "1")
        return

    ordinary_group = "!" + MANAGER
    for node in nodes:
        if node.get("groups") in (MANAGER, ordinary_group):
            continue
        if node.get("groups"):
            raise ValueError("Unexpected Order Creator form field visibility.")
        manager_node = deepcopy(node)
        manager_node.set("groups", MANAGER)
        manager_node.set("readonly", "not id")
        node.set("groups", ordinary_group)
        node.set("readonly", "1")
        node.addnext(manager_node)


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    for view_id, (view_type, view_name) in VIEWS.items():
        view = env["ir.ui.view"].browse(view_id).exists()
        if (not view or not view.active or view.model != "sale.order"
                or view.type != view_type or view.name != view_name):
            raise ValueError(f"Unexpected Order Creator view {view_id}.")
        root = etree.fromstring(view.arch_db.encode())
        if not root.xpath(".//field[@name=$name]", name=CREATOR):
            raise ValueError(f"Order Creator field missing in view {view_id}.")
        _update_creator_view(root, view_type)
        arch = etree.tostring(root, encoding="unicode")
        if arch != view.arch_db:
            view.write({"arch_db": arch})
