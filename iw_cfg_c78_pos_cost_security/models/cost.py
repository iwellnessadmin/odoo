"""Cost fields stay server-side. POS terminals, even shared manager logins, receive no costs."""
from odoo import api, fields, models, _
from odoo.exceptions import UserError

# C78 provisional least privilege: only existing system or Accounting manager roles.
# No new privileges assigned; any additional role requires the company role-matrix decision.
COST_GROUPS = "base.group_system,account.group_account_manager"
PRODUCT_KEYS = frozenset(("standard_price", "total_value"))
LINE_KEYS = frozenset(("total_cost", "margin", "margin_percent"))
ORDER_KEYS = frozenset(("margin", "margin_percent"))
PRIVATE_PAYLOAD = {
    "product.product": PRODUCT_KEYS,
    "product.template": PRODUCT_KEYS,
    "pos.order.line": LINE_KEYS,
    "pos.order": ORDER_KEYS,
    "report.pos.order": ORDER_KEYS,
}

def _without(fields_list, names):
    return [field for field in fields_list if field not in names]

def _strip_records(rows, names):
    for row in rows:
        for field in names:
            row.pop(field, None)
    return rows

def _sec_pricelist(config):
    """Never approximate a cost-formula selling price at the terminal.
    Read only existing configured pricelist graphs; no changes, no cost read or price disclosure.
    """
    config.ensure_one()
    config.check_access("read")
    pending = config.sudo()._get_available_pricelists()
    seen = set()
    Item = config.env["product.pricelist.item"].sudo()
    while pending:
        if pending.filtered(lambda p: p.company_id and p.company_id != config.company_id):
            raise UserError(_("POS pricelist belongs to another company."))
        ids = set(pending.ids) - seen
        if not ids:
            break
        seen.update(ids)
        if len(seen) > 1000:
            raise UserError(_("POS pricelist dependencies require review."))
        items = Item.search([("pricelist_id", "in", sorted(ids))])
        if items.filtered(lambda r: r.base == "standard_price"):
            raise UserError(_("This POS uses a cost-based pricelist. Ask an authorized manager to configure an approved retail pricelist before opening the terminal."))
        pending = items.filtered(lambda r: r.base == "pricelist").base_pricelist_id
    return True

class ProductTemplate(models.Model):
    _inherit = "product.template"
    standard_price = fields.Float(groups=COST_GROUPS)

    @api.model
    def _load_pos_data_fields(self, config):
        return _without(super()._load_pos_data_fields(config), PRODUCT_KEYS)

    def _convert_pos_data_currency(self, records, config, price_field, currency_field):
        if price_field in PRODUCT_KEYS:
            _strip_records(records, PRODUCT_KEYS)
            return
        return super()._convert_pos_data_currency(records, config, price_field, currency_field)

    @api.model
    def _load_pos_data_read(self, records, config):
        return _strip_records(super()._load_pos_data_read(records, config), PRODUCT_KEYS)

    def get_product_info_pos(self, price, quantity, pos_config_id, product_variant_id=False):
        self.ensure_one()
        self.check_access("read")
        config = self.env["pos.config"].browse(pos_config_id).exists()
        if not config:
            raise UserError(_("POS configuration is not available."))
        _sec_pricelist(config)
        data = super().get_product_info_pos(price, quantity, pos_config_id, product_variant_id)
        # Native endpoint otherwise returns vendor quotes incl. purchase price to terminals.
        data["suppliers"] = []
        return data

class ProductProduct(models.Model):
    _inherit = "product.product"
    standard_price = fields.Float(groups=COST_GROUPS)
    total_value = fields.Monetary(groups=COST_GROUPS)

    @api.model
    def _load_pos_data_fields(self, config):
        return _without(super()._load_pos_data_fields(config), PRODUCT_KEYS)

    def _convert_pos_data_currency(self, records, config, price_field, currency_field):
        if price_field in PRODUCT_KEYS:
            _strip_records(records, PRODUCT_KEYS)
            return
        return super()._convert_pos_data_currency(records, config, price_field, currency_field)

    @api.model
    def _load_pos_data_read(self, records, config):
        return _strip_records(super()._load_pos_data_read(records, config), PRODUCT_KEYS)

class PosOrderLine(models.Model):
    _inherit = "pos.order.line"
    # Never copy a restricted cost into a new/refund line; recalculate server-side.
    total_cost = fields.Float(groups=COST_GROUPS, copy=False)
    is_total_cost_computed = fields.Boolean(copy=False)
    margin = fields.Monetary(groups=COST_GROUPS)
    margin_percent = fields.Float(groups=COST_GROUPS)

    @api.model
    def _load_pos_data_fields(self, config):
        return _without(super()._load_pos_data_fields(config), LINE_KEYS)

    @api.model
    def _load_pos_data_read(self, records, config):
        return _strip_records(super()._load_pos_data_read(records, config), LINE_KEYS)

    def _compute_total_cost(self, at_closing=False):
        # Native private cost routine only, not an RPC method. Keep normal record access
        # checked before elevating the native computation (including all installed overrides).
        self.check_access("read")
        self.check_access("write")
        return super(PosOrderLine, self.sudo())._compute_total_cost(at_closing=at_closing)

class PosOrder(models.Model):
    _inherit = "pos.order"
    margin = fields.Monetary(groups=COST_GROUPS)
    margin_percent = fields.Float(groups=COST_GROUPS)

    @api.model
    def _load_pos_data_fields(self, config):
        return _without(super()._load_pos_data_fields(config), ORDER_KEYS)

    @api.model
    def _load_pos_data_read(self, records, config):
        return _strip_records(super()._load_pos_data_read(records, config), ORDER_KEYS)

class ReportPosOrder(models.Model):
    _inherit = "report.pos.order"
    margin = fields.Monetary(groups=COST_GROUPS)

class SaleOrder(models.Model):
    _inherit = "sale.order"
    margin = fields.Monetary(groups=COST_GROUPS)
    margin_percent = fields.Float(groups=COST_GROUPS)

class SaleOrderLine(models.Model):
    _inherit = "sale.order.line"
    total_cost = fields.Float(groups=COST_GROUPS)
    margin = fields.Float(groups=COST_GROUPS)
    margin_percent = fields.Float(groups=COST_GROUPS)
    purchase_price = fields.Float(groups=COST_GROUPS)

class SaleReport(models.Model):
    _inherit = "sale.report"
    margin = fields.Monetary(groups=COST_GROUPS)
    margin_percent = fields.Float(groups=COST_GROUPS)
    purchase_price = fields.Monetary(groups=COST_GROUPS)

class PosConfig(models.Model):
    _inherit = "pos.config"

    @api.model
    def _load_pos_data_read(self, records, config):
        rows = super()._load_pos_data_read(records, config)
        # Native popup guard. Do not write or change the configuration itself.
        for row in rows:
            if "is_margins_costs_accessible_to_every_user" in row:
                row["is_margins_costs_accessible_to_every_user"] = False
        return rows

class PosSession(models.Model):
    _inherit = "pos.session"

    def load_data(self, local_data=None):
        self.ensure_one()
        self.check_access("read")
        _sec_pricelist(self.config_id)
        payload = super().load_data(local_data or {})
        # Guard both full bootstrap metadata and incremental/only_records response.
        for model, names in PRIVATE_PAYLOAD.items():
            data = payload.get(model)
            if isinstance(data, list):
                _strip_records(data, names)
            elif isinstance(data, dict):
                _strip_records(data.get("records", []), names)
                if isinstance(data.get("fields"), list):
                    data["fields"] = _without(data["fields"], names)
                if isinstance(data.get("relations"), dict):
                    for name in names:
                        data["relations"].pop(name, None)
        cfg = payload.get("pos.config")
        for row in cfg if isinstance(cfg, list) else (cfg or {}).get("records", []):
            if "is_margins_costs_accessible_to_every_user" in row:
                row["is_margins_costs_accessible_to_every_user"] = False
        return payload
