from lxml import etree
from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    # The dedicated list also uses Studio fields, which are loaded after module updates.
    env = api.Environment(cr, SUPERUSER_ID, {})
    view = env["ir.ui.view"].browse(3197).exists()
    if not view or view.model != "account.move" or view.type != "list":
        return

    root = etree.fromstring(view.arch_db.encode())
    if root.tag != "list" or root.get("js_class") != "iw_sales_invoice_list":
        return

    status_fields = root.findall("field[@name='payment_state']")
    if len(status_fields) != 1:
        raise ValueError("Expected one Payment Status field in the Sales Invoices list.")
    status = status_fields[0]
    if root.find("field[@name='iw_review_payment_method']") is None:
        status.addprevious(etree.Element("field", name="iw_review_payment_method", readonly="1"))
    status.set("widget", "iw_sales_invoice_payment_status")
    view.arch_db = etree.tostring(root, encoding="unicode")
