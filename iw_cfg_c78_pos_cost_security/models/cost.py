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
        """Public-only product popup; never instantiate native vendor quote payload.
        The installed V20 point_of_sale method reads seller.price before returning,
        so post-response suppression is insufficient once fields are access-restricted.
        Preserve its retail helpers and installed pos_stock augmentation under the
        original caller. There is deliberately no elevated product/supplier/stock read.
        """
        self.ensure_one()
        self.check_access("read")
        config = self.env["pos.config"].browse(pos_config_id).exists()
        if len(config) != 1:
            raise UserError(_("POS configuration is not available."))
        _sec_pricelist(config)  # includes config read check and cost-formula rejection
        if config.company_id not in self.env.companies or (self.company_id and self.company_id != config.company_id):
            raise UserError(_("This POS product is not available for the selected company."))

        product_variant = self.env["product.product"]
        if product_variant_id:
            product_variant = product_variant.browse(product_variant_id).exists()
            if len(product_variant) != 1:
                raise UserError(_("POS product variant is not available."))
            product_variant.check_access("read")
            if product_variant.product_tmpl_id != self or (product_variant.company_id and product_variant.company_id != config.company_id):
                raise UserError(_("POS product variant does not belong to this product or company."))
        template_or_variant = product_variant or self

        # Native retail tax lookup; the native narrow company-parent read is kept
        # solely to identify inherited company tax rules, not to read product costs.
        tax_to_use = self.env["account.tax"]
        company = config.company_id
        tax_company_ids = set()
        while company:
            tax_company_ids.add(company.id)
            if not tax_to_use:
                tax_to_use = self.taxes_id.filtered(lambda tax: tax.company_id.id == company.id)
            if tax_to_use:
                break
            company = company.sudo().parent_id
        fiscal_position_id = self.env.context.get("fiscal_position_id")
        if fiscal_position_id:
            fiscal_position = self.env["account.fiscal.position"].browse(fiscal_position_id).exists()
            if len(fiscal_position) != 1:
                raise UserError(_("POS fiscal position is not available."))
            fiscal_position.check_access("read")
            if fiscal_position.company_id and fiscal_position.company_id.id not in tax_company_ids:
                raise UserError(_("POS fiscal position belongs to another company."))
            tax_to_use = fiscal_position.map_tax(tax_to_use)
        taxes = tax_to_use.compute_all(price, config.currency_id, quantity, self)
        grouped_taxes = {}
        for tax in taxes["taxes"]:
            detail = grouped_taxes.setdefault(tax["id"], {"name": tax["name"], "amount": 0})
            detail["amount"] += tax["amount"] / quantity if quantity else 0

        pricelists = config.available_pricelist_ids if config.use_pricelist else config.pricelist_id
        prices_by_id = pricelists._price_get(template_or_variant, quantity) if pricelists else False
        pricelist_list = [{"name": pl.name, "price": prices_by_id[pl.id]} for pl in pricelists]

        variants = [
            {
                "name": line.attribute_id.name,
                "values": [{"name": name, "search": f"{self.name} {name}"} for name in line.value_ids.mapped("name")],
            }
            for line in self.attribute_line_ids
        ]

        # Installed pos_stock extension currently contributes these same public
        # quantity keys. Compute in the known config company/warehouse scope and
        # retain ordinary caller record access, without supplier quote traversal.
        warehouse_list = []
        for warehouse in self.env["stock.warehouse"].search([("company_id", "=", config.company_id.id)]):
            warehouse_context = {"warehouse_id": warehouse.id}
            scoped = template_or_variant.with_context(warehouse_context)
            warehouse_list.append({
                "id": warehouse.id,
                "name": warehouse.name,
                "available_quantity": scoped.qty_available,
                "free_qty": (scoped.free_qty if product_variant else sum(self.product_variant_ids.with_context(warehouse_context).mapped("free_qty"))),
                "forecasted_quantity": scoped.virtual_available,
                "uom": template_or_variant.uom_name,
            })
        preferred = config.picking_type_id.warehouse_id.id
        warehouse_list.sort(key=lambda warehouse: warehouse["id"] != preferred)

        return {
            "all_prices": {
                "price_without_tax": taxes["total_excluded"] / quantity if quantity else 0,
                "price_with_tax": taxes["total_included"] / quantity if quantity else 0,
                "tax_details": list(grouped_taxes.values()),
            },
            "pricelists": pricelist_list,
            "suppliers": [],
            "variants": variants,
            "optional_products": self.pos_optional_product_ids.read(["id", "name", "list_price"]),
            "free_qty": template_or_variant.qty_available,
            "uom": template_or_variant.uom_name,
            "warehouses": warehouse_list,
        }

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


# C78 R10: vendor quotation amounts/discounts are distinct from company valuation
# and POS margins. Preserve legitimate existing Purchase role access; do not grant
# Purchase-only users standard/FIFO cost and do not modify any native ACL or role.
VENDOR_QUOTE_GROUPS = (
    "base.group_system,account.group_account_manager,"
    "purchase.group_purchase_user,purchase.group_purchase_manager"
)


class ProductSupplierInfo(models.Model):
    _inherit = "product.supplierinfo"

    # R9 installed V20 metadata: all three existing fields are Float.
    # Incremental field attributes only; native compute, store, precision,
    # readonly, defaults and all other inherited semantics remain untouched.
    price = fields.Float(groups=VENDOR_QUOTE_GROUPS)
    price_discounted = fields.Float(groups=VENDOR_QUOTE_GROUPS)
    discount = fields.Float(groups=VENDOR_QUOTE_GROUPS)
