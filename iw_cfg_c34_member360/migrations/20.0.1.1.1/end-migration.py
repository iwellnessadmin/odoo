"""Load and validate the legacy customer form after the full registry is ready."""
from odoo import api, SUPERUSER_ID
from odoo.tools.convert import convert_file
from odoo.exceptions import UserError


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    if not env.registry.loaded:
        raise UserError("R243 legacy customer form requires a fully loaded registry.")
    partner = env["res.partner"]
    required = {
        "x_studio_customer_no": "char",
        "x_studio_cust_create_date": "date",
        "x_studio_first_purchase_date": "date",
        "x_studio_last_purchase_date": "date",
        "x_studio_12m_sales_amount": "monetary",
        "x_studio_12m_sales_count": "integer",
        "x_studio_total_sales_amount": "monetary",
        "x_studio_total_sales_count": "integer",
        "iw_legacy_origin": "boolean",
        "iw_legacy_since": "date",
        "iw_legacy_first_purchase": "date",
        "iw_legacy_last_purchase": "date",
    }
    missing = sorted(name for name, kind in required.items()
                     if name not in partner._fields or partner._fields[name].type != kind)
    if missing:
        raise UserError("R243 required contact schema mismatch: " + ", ".join(missing))
    # Reload only our own view; the XML also repeats the idempotent numbering control.
    # Do not change the Studio fields, native currency field, or installed parent view.
    convert_file(env, "iw_cfg_c34_member360", "views/legacy_customer.xml",
                 {}, mode="init", noupdate=False, kind="data")
    view = env.ref("iw_cfg_c34_member360.partner_form_legacy_customer")
    if not view.active:
        raise UserError("R243 validated legacy customer view is inactive.")
    # Use Odoo's normal full view validation, never a validation bypass.
    view.with_context(ir_ui_view_partial_validation=False)._check_xml()
