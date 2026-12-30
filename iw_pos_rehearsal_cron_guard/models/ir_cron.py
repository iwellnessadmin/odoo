import hashlib

from odoo import api, models
from odoo.exceptions import ValidationError

# REVIEW CANDIDATE only. Initial-load guard scoped to this rehearsal DB.
TARGET_DATABASE_SHA256 = "dd1511cab9e6e2900b5ebabbb8037a95c01279a35710507c47ef7d78323334e3"


def _is_target_database(env):
    return hashlib.sha256(env.cr.dbname.encode("utf-8")).hexdigest() == TARGET_DATABASE_SHA256
TARGET_MODULES = frozenset("""
account_followup google_address_autocomplete iot_webserial loyalty
partner_autocomplete planning point_of_sale pos_account_reports
pos_barcodelookup pos_enterprise pos_hr pos_hr_mobile pos_loyalty
pos_mobile pos_mobile_android pos_mrp pos_online_payment
pos_partner_autocomplete pos_planning pos_sale pos_sale_loyalty
pos_sale_margin pos_sale_planning pos_sale_stock pos_settle_due pos_stock
pos_stock_enterprise product_barcodelookup sale_account_accountant
sale_margin sale_planning sale_service sale_loyalty sale_stock_margin
spreadsheet_dashboard_pos_hr
""".split())
EXPECTED = frozenset({
    "account_followup.ir_cron_follow_up",
    "planning.ir_cron_forecast_schedule",
    "point_of_sale.ir_cron_pos_auto_order_invoicing",
    "point_of_sale.ir_cron_process_pos_orders",
    "point_of_sale.ir_cron_snooze_cleanup",
    "pos_enterprise.preparation_display_delete_cron",
    "product_barcodelookup.ir_cron_fetch_image",
})


def _xmlid_exists(env, xmlid):
    module, name = xmlid.split(".", 1)
    return bool(env["ir.model.data"].search_count([
        ("module", "=", module), ("name", "=", name),
    ], limit=1))


def pre_init_hook(env):
    """Require initial installation on the exact empty-of-target-crons MAIN."""
    if not _is_target_database(env):
        raise ValidationError("POS rehearsal guard: unexpected database.")
    conflicts = sorted(x for x in EXPECTED if _xmlid_exists(env, x))
    if conflicts:
        raise ValidationError("POS rehearsal guard: pre-existing target XML ID: %s" % ", ".join(conflicts))
    states = env["ir.module.module"].search([("name", "in", sorted(TARGET_MODULES))])
    if set(states.mapped("name")) != TARGET_MODULES:
        raise ValidationError("POS rehearsal guard: native registry preimage incomplete.")
    if any(m.state != "uninstalled" for m in states):
        raise ValidationError("POS rehearsal guard: unexpected native module state.")


class IrCron(models.Model):
    _inherit = "ir.cron"

    @api.model
    def _load_records(self, data_list, update=False):
        """Use native XML-load boundary before first create, not post-commit cleanup.

        Existing unrelated XML IDs and manual writes are not touched.
        A targeted update/collision or unknown target-module cron fails closed.
        Do not remove or alter this temporary admission guard without review.
        """
        if _is_target_database(self.env):
            guarded = []
            for data in data_list:
                xid = data.get("xml_id") or ""
                module = xid.split(".", 1)[0]
                if module not in TARGET_MODULES:
                    continue
                if xid not in EXPECTED:
                    raise ValidationError("POS rehearsal guard: unreviewed cron XML ID: %s" % xid)
                if update or _xmlid_exists(self.env, xid):
                    raise ValidationError("POS rehearsal guard: unexpected update/existing cron: %s" % xid)
                values = data.get("values")
                if not isinstance(values, dict):
                    raise ValidationError("POS rehearsal guard: malformed load values.")
                guarded.append(values)
            # No partial input mutation if any row above fails validation.
            for values in guarded:
                values["active"] = False
        return super()._load_records(data_list, update=update)
