from odoo import api, fields, models
from odoo.exceptions import AccessError, MissingError, ValidationError
from odoo.tools.sql import column_exists

STATUS_FIELD = "iw_so_invoice_status"
CREATOR_FIELD = "iw_order_creator_id"
CREATOR_MANAGER_GROUP = "sales_team.group_sale_manager"
UNKNOWN = "—"
STATUS_LABELS = ("Sales Order", "Draft Invoice", "Posted Invoice")
DASHBOARD_FILTER_FIELDS = frozenset({
    "id", "name", "state", "company_id", "user_id", "partner_id", "team_id",
    "create_uid", "iw_order_creator_id", "write_uid", "date_order", "create_date", "write_date",
    "validity_date", "commitment_date", "x_studio_delivery_date", "invoice_status",
    "delivery_status", "warehouse_id", "pricelist_id", "currency_id", "amount_total",
    "amount_untaxed", "client_order_ref", "origin", "reference", "campaign_id",
    "medium_id", "source_id",
})
DASHBOARD_FILTER_OPERATORS = frozenset({
    "=", "!=", "<", ">", "<=", ">=", "in", "not in", "like", "not like",
    "ilike", "not ilike", "=like", "=ilike", "=?", "child_of", "parent_of",
})


def _validate_dashboard_domain(domain):
    """Do not allow aggregate queries over hidden invoice relations or fields."""
    if not isinstance(domain, (list, tuple)) or len(domain) > 200:
        raise AccessError("Counts are unavailable for this filter.")
    for term in domain:
        if isinstance(term, str) and term in ("&", "|", "!"):
            continue
        if (not isinstance(term, (list, tuple)) or len(term) != 3
                or not isinstance(term[0], str) or term[0] not in DASHBOARD_FILTER_FIELDS
                or not isinstance(term[1], str) or term[1] not in DASHBOARD_FILTER_OPERATORS):
            raise AccessError("Counts are unavailable for this filter.")
        value = term[2]
        values = value if term[1] in ("in", "not in") else [value]
        if not isinstance(values, (list, tuple)) or len(values) > 1000:
            raise AccessError("Counts are unavailable for this filter.")
        if any(not isinstance(item, (str, int, float, bool, type(None)))
               or (isinstance(item, str) and len(item) > 1000) for item in values):
            raise AccessError("Counts are unavailable for this filter.")
    return list(domain)


def _bounded_status(caller_order, company_id):
    """Only the checked compute below may call this module-private function."""
    order = caller_order.with_context(
        {}, allowed_company_ids=[company_id], prefetch_fields=False, active_test=False
    ).sudo()
    if order.company_id.id != company_id or order.state != "sale":
        return UNKNOWN
    lines = order.order_line.filtered(lambda line: not line.display_type)
    if not lines or any(line.company_id.id != company_id or line.is_downpayment for line in lines):
        return UNKNOWN

    # Establish exact identity before reading document fields, including cancelled history.
    linked_ids = set(lines.mapped("invoice_lines").ids)
    invoice_lines = order.env["account.move.line"].search([
        ("id", "in", list(linked_ids)), ("company_id", "=", company_id),
    ], order="id")
    if set(invoice_lines.ids) != linked_ids:
        return UNKNOWN
    order_line_ids = set(lines.ids)
    for line in invoice_lines:
        if len(line.sale_line_ids) != 1 or line.sale_line_ids.id not in order_line_ids:
            return UNKNOWN
    move_ids = set(invoice_lines.mapped("move_id").ids)
    moves = order.env["account.move"].search([
        ("id", "in", list(move_ids)), ("company_id", "=", company_id),
        ("move_type", "=", "out_invoice"),
    ], order="id")
    if set(moves.ids) != move_ids or any(move.reversed_entry_id for move in moves):
        return UNKNOWN
    if move_ids and order.env["account.move"].search_count([
        ("company_id", "=", company_id), ("reversed_entry_id", "in", list(move_ids)),
    ], limit=1):
        return UNKNOWN
    # Only per-line quantities with unambiguous SO attribution are supported.
    if move_ids and order.env["account.move.line"].search_count([
        ("company_id", "=", company_id), ("move_id", "in", list(move_ids)),
        ("sale_line_ids", "any", [("order_id", "!=", order.id)]),
    ], limit=1):
        return UNKNOWN

    states = set(moves.mapped("state"))
    if states not in (set(), {"cancel"}, {"draft"}, {"posted"}):
        return UNKNOWN
    for line in lines:
        uom = line.product_uom_id
        if not uom:
            return UNKNOWN
        ordered, billed, remaining = line.product_uom_qty, line.qty_invoiced, line.qty_to_invoice
        if uom.compare(ordered, 0) <= 0:
            return UNKNOWN
        if states in (set(), {"cancel"}):
            if uom.compare(billed, 0) != 0:
                return UNKNOWN
            remaining_sign = uom.compare(remaining, 0)
            if remaining_sign < 0:
                return UNKNOWN
        elif (uom.compare(billed, ordered) != 0
              or uom.compare(remaining, 0) != 0):
            return UNKNOWN
    if states == {"draft"}:
        return "Draft Invoice"
    if states == {"posted"}:
        return "Posted Invoice"
    return "Sales Order"


class SaleOrder(models.Model):
    _inherit = "sale.order"

    iw_order_creator_id = fields.Many2one(
        "res.users", string="Order Creator", required=True,
        default=lambda self: self.env.user, copy=False, tracking=True,
        ondelete="restrict",
        domain="[('share', '=', False), ('active', '=', True), ('company_ids', 'in', [company_id])]",
        help="Business order creator. Defaults to the logged-in user and can be corrected. The original Created by audit remains unchanged.",
    )

    def _auto_init(self):
        # Create and backfill before the ORM applies the new field's default.
        # Otherwise all historical orders would inherit the upgrade user.
        if not column_exists(self.env.cr, "sale_order", "iw_order_creator_id"):
            self.env.cr.execute("ALTER TABLE sale_order ADD COLUMN iw_order_creator_id INTEGER")
            self.env.cr.execute(
                "UPDATE sale_order SET iw_order_creator_id = create_uid WHERE create_uid IS NOT NULL"
            )
        return super()._auto_init()

    @api.constrains("iw_order_creator_id", "company_id")
    def _check_iw_order_creator_company(self):
        for order in self:
            creator = order.iw_order_creator_id
            if creator and (creator.share or order.company_id not in creator.company_ids):
                raise ValidationError("Order Creator must be an internal user of the order company.")

    iw_so_invoice_status = fields.Char(
        string="Status", compute="_compute_iw_so_invoice_status", compute_sudo=False,
        readonly=True, store=False, copy=False, groups="sales_team.group_sale_salesman",
    )

    @api.model
    def iw_get_invoice_status_counts(self, domain):
        """Count the complete current filtered SO set under ordinary caller access."""
        if self.env.su or not self.env.user.has_group("sales_team.group_sale_salesman"):
            raise AccessError("Sales order counts are unavailable.")
        domain = _validate_dashboard_domain(domain)
        company_id = self.env.company.id
        orders = self.with_context({}, allowed_company_ids=[company_id]).search([
            ("company_id", "=", company_id), ("state", "=", "sale"),
        ] + domain, order="id")
        counts = dict.fromkeys(STATUS_LABELS, 0)
        for order in orders:
            status = order.iw_so_invoice_status
            if status in counts:
                counts[status] += 1
        return counts

    @api.depends_context("uid", "company")
    @api.depends(
        "state", "company_id", "order_line.display_type", "order_line.is_downpayment",
        "order_line.product_uom_qty", "order_line.product_uom_id",
        "order_line.qty_invoiced", "order_line.qty_to_invoice",
        "order_line.invoice_lines.sale_line_ids", "order_line.invoice_lines.move_id.state",
        "order_line.invoice_lines.move_id.move_type",
        "order_line.invoice_lines.move_id.reversed_entry_id",
        "order_line.invoice_lines.move_id.reversal_move_ids",
        "order_line.invoice_lines.move_id.line_ids.sale_line_ids",
    )
    def _compute_iw_so_invoice_status(self):
        allowed = not self.env.su and self.env.user.has_group("sales_team.group_sale_salesman")
        for order in self:
            value = UNKNOWN
            if allowed and isinstance(order.id, int) and order.id > 0:
                try:
                    order.check_access("read")
                    company_id = order.env.company.id
                    if order.company_id.id == company_id and order.state == "sale":
                        value = _bounded_status(order, company_id)
                except (AccessError, MissingError):
                    value = UNKNOWN
            order.iw_so_invoice_status = value

    @api.model_create_multi
    def create(self, vals_list):
        if ("default_" + STATUS_FIELD in self.env.context
                or any(STATUS_FIELD in vals for vals in vals_list)):
            raise AccessError("Sales order invoice status is read-only.")
        creator_id = self.env.uid
        if (self.env.context.get("default_" + CREATOR_FIELD, creator_id) != creator_id
                or any(vals.get(CREATOR_FIELD, creator_id) != creator_id for vals in vals_list)):
            raise AccessError("The order creator defaults to the signed-in user. Save the order before correcting it.")
        return super().create([dict(vals, iw_order_creator_id=creator_id) for vals in vals_list])

    def write(self, vals):
        if STATUS_FIELD in vals:
            raise AccessError("Sales order invoice status is read-only.")
        if CREATOR_FIELD not in vals or not self:
            return super().write(vals)

        self.check_access("write")
        creator_id = vals[CREATOR_FIELD]
        changed_orders = self.filtered(lambda order: order.iw_order_creator_id.id != creator_id)
        if not changed_orders:
            # Keep an unchanged value from overwriting another transaction's correction.
            remaining_vals = dict(vals)
            del remaining_vals[CREATOR_FIELD]
            return super().write(remaining_vals)

        if self.env.su or not self.env.user.has_group(CREATOR_MANAGER_GROUP):
            raise AccessError("Only a Sales Administrator may correct the order creator.")

        if type(creator_id) is not int or creator_id <= 0:
            raise ValidationError("Select an active internal Order Creator from the order company.")
        creator = self.env["res.users"].browse(creator_id).exists()
        allowed_company_ids = set(self.env.companies.ids)
        order_company_ids = set(changed_orders.company_id.ids)
        if "company_id" in vals:
            order_company_ids.add(vals["company_id"])
        if not order_company_ids <= allowed_company_ids:
            raise AccessError("You may only correct the order creator within your allowed companies.")
        if (not creator or not creator.active or creator.share
                or not order_company_ids <= set(creator.company_ids.ids)):
            raise ValidationError("Select an active internal Order Creator from the order company.")

        tracked_orders = self.with_context(mail_notrack=False, tracking_disable=False)
        return super(SaleOrder, tracked_orders).write(vals)

INVOICE_COUNT_KEYS = ("draft", "posted", "partial", "paid", "total")
INVOICE_FILTER_FIELDS = frozenset({
    "id", "name", "state", "payment_state", "move_type", "company_id", "partner_id",
    "commercial_partner_id", "invoice_date", "invoice_date_due", "date", "create_date",
    "write_date", "create_uid", "write_uid", "invoice_user_id", "invoice_origin",
    "ref", "payment_reference", "journal_id", "currency_id", "team_id",
    "x_sales_channel_id", "delivery_date", "invoice_payment_term_id",
})
INVOICE_FILTER_OPERATORS = frozenset({
    "=", "!=", "<", ">", "<=", ">=", "in", "not in", "like", "not like",
    "ilike", "not ilike", "=like", "=ilike", "=?",
})


def _validate_invoice_count_domain(domain):
    """Only ordinary visible invoice search fields, never relational subqueries."""
    if not isinstance(domain, (list, tuple)) or len(domain) > 200:
        raise AccessError("Invoice counts are unavailable for this filter.")
    for term in domain:
        if isinstance(term, str) and term in ("&", "|", "!"):
            continue
        if (not isinstance(term, (list, tuple)) or len(term) != 3
                or not isinstance(term[0], str) or term[0] not in INVOICE_FILTER_FIELDS
                or not isinstance(term[1], str) or term[1] not in INVOICE_FILTER_OPERATORS):
            raise AccessError("Invoice counts are unavailable for this filter.")
        values = term[2] if term[1] in ("in", "not in") else [term[2]]
        if not isinstance(values, (list, tuple)) or len(values) > 1000:
            raise AccessError("Invoice counts are unavailable for this filter.")
        if any(not isinstance(item, (str, int, float, bool, type(None)))
               or (isinstance(item, str) and len(item) > 1000) for item in values):
            raise AccessError("Invoice counts are unavailable for this filter.")
    return list(domain)


def _invoice_group_counts(groups):
    counts = dict.fromkeys(INVOICE_COUNT_KEYS, 0)
    for state, payment_state, count in groups:
        counts["total"] += count
        if state == "draft":
            counts["draft"] += count
        elif state == "posted":
            key = payment_state if payment_state in ("partial", "paid") else "posted"
            counts[key] += count
    return counts


class AccountMove(models.Model):
    _inherit = "account.move"

    @api.model
    def iw_get_sales_invoice_counts(self, domain):
        """Five SD03 counts for the complete ordinary caller-visible invoice scope."""
        if self.env.su or not self.env.user.has_group("sales_team.group_sale_salesman"):
            raise AccessError("Sales invoice counts are unavailable.")
        domain = _validate_invoice_count_domain(domain)
        company_id = self.env.company.id
        invoices = self.with_context({}, allowed_company_ids=[company_id])
        groups = invoices._read_group(
            [("company_id", "=", company_id), ("move_type", "=", "out_invoice")] + domain,
            groupby=["state", "payment_state"], aggregates=["__count"],
        )
        return _invoice_group_counts(groups)

def _visible_customer_number(document):
    """Read the selected customer's number with the caller's existing access."""
    try:
        document.check_access("read")
        partner = document.partner_id
        if not partner:
            return False
        partner.check_access("read")
        return partner.x_studio_customer_no or False
    except (AccessError, MissingError):
        return False


class SaleOrderListColumns(models.Model):
    _inherit = "sale.order"

    iw_customer_no = fields.Char(
        string="Customer No.", compute="_compute_iw_customer_no", compute_sudo=False,
        readonly=True, store=False, copy=False, groups="sales_team.group_sale_salesman",
    )

    @api.depends_context("uid", "company")
    @api.depends("partner_id", "partner_id.x_studio_customer_no")
    def _compute_iw_customer_no(self):
        for order in self:
            order.iw_customer_no = _visible_customer_number(order)


class AccountMoveListColumns(models.Model):
    _inherit = "account.move"

    iw_customer_no = fields.Char(
        string="Customer No.", compute="_compute_iw_customer_no", compute_sudo=False,
        readonly=True, store=False, copy=False, groups="sales_team.group_sale_salesman",
    )

    @api.depends_context("uid", "company")
    @api.depends("partner_id", "partner_id.x_studio_customer_no")
    def _compute_iw_customer_no(self):
        for move in self:
            move.iw_customer_no = _visible_customer_number(move)

# Owner approved the narrow source-attribution read on 7 December 2026 HKT.


def _bounded_invoice_order_creator(caller_move, company_id):
    """Return only a creator name for a single complete current source SO."""
    move = caller_move.with_context(
        {}, allowed_company_ids=[company_id], prefetch_fields=False, active_test=False
    ).sudo()
    if move.company_id.id != company_id or move.move_type != "out_invoice":
        return False
    invoice_lines = move.invoice_line_ids
    if any(line.display_type not in ("product", "line_section", "line_subsection", "line_note")
           for line in invoice_lines):
        return False
    lines = invoice_lines.filtered(lambda line: line.display_type == "product")
    if not lines:
        return False
    source_orders = move.env["sale.order"]
    for line in lines:
        if line.company_id.id != company_id or not line.sale_line_ids:
            return False
        for source_line in line.sale_line_ids:
            order = source_line.order_id
            if (not order or source_line.company_id.id != company_id
                    or order.company_id.id != company_id):
                return False
            source_orders |= order
    if len(source_orders) != 1 or not source_orders.iw_order_creator_id:
        return False
    return source_orders.iw_order_creator_id.name or False


class InvoiceOrderCreator(models.Model):
    _inherit = "account.move"

    iw_order_creator = fields.Char(
        string="Order Creator", compute="_compute_iw_order_creator", compute_sudo=False,
        readonly=True, store=False, copy=False, groups="sales_team.group_sale_salesman",
    )

    @api.depends_context("uid", "company")
    @api.depends(
        "company_id", "move_type", "invoice_line_ids.display_type",
        "invoice_line_ids.sale_line_ids.order_id.iw_order_creator_id.name",
    )
    def _compute_iw_order_creator(self):
        allowed = not self.env.su and self.env.user.has_group("sales_team.group_sale_salesman")
        for move in self:
            value = False
            if allowed and isinstance(move.id, int) and move.id > 0:
                try:
                    move.check_access("read")
                    company_id = move.env.company.id
                    if move.company_id.id == company_id and move.move_type == "out_invoice":
                        value = _bounded_invoice_order_creator(move, company_id)
                except (AccessError, MissingError):
                    value = False
            move.iw_order_creator = value

    @api.model_create_multi
    def create(self, vals_list):
        if ("default_iw_order_creator" in self.env.context
                or any("iw_order_creator" in vals for vals in vals_list)):
            raise AccessError("Order Creator is read-only.")
        return super().create(vals_list)

    def write(self, vals):
        if "iw_order_creator" in vals:
            raise AccessError("Order Creator is read-only.")
        return super().write(vals)


def _visible_invoice_customer_owner(move, company_id):
    """Return the readable source SO owner; never elevate the owner read."""
    # Revalidate completeness now; the cached creator field is not a certificate.
    # This existing helper returns only the already approved creator name.
    if not _bounded_invoice_order_creator(move, company_id):
        return False
    invoice_lines = move.invoice_line_ids
    invoice_lines.check_access("read")
    lines = invoice_lines.filtered(lambda line: line.display_type == "product")
    if not lines:
        return False
    source_orders = move.env["sale.order"]
    for line in lines:
        if line.company_id.id != company_id or not line.sale_line_ids:
            return False
        source_lines = line.sale_line_ids
        source_lines.check_access("read")
        for source_line in source_lines:
            order = source_line.order_id
            if not order:
                return False
            order.check_access("read")
            if source_line.company_id.id != company_id or order.company_id.id != company_id:
                return False
            source_orders |= order
    if len(source_orders) != 1:
        return False
    owner = source_orders.user_id
    if not owner:
        return False
    owner.check_access("read")
    return owner.name or False


class InvoiceCustomerOwner(models.Model):
    _inherit = "account.move"

    iw_customer_owner = fields.Char(
        string="Customer Owner", compute="_compute_iw_customer_owner", compute_sudo=False,
        readonly=True, store=False, copy=False, groups="sales_team.group_sale_salesman",
    )

    @api.depends_context("uid", "company")
    @api.depends(
        "company_id", "move_type", "invoice_line_ids.display_type",
        "invoice_line_ids.company_id", "invoice_line_ids.sale_line_ids",
        "invoice_line_ids.sale_line_ids.company_id",
        "invoice_line_ids.sale_line_ids.order_id.company_id",
        "invoice_line_ids.sale_line_ids.order_id.iw_order_creator_id.name",
        "invoice_line_ids.sale_line_ids.order_id.user_id.name",
    )
    def _compute_iw_customer_owner(self):
        allowed = not self.env.su and self.env.user.has_group("sales_team.group_sale_salesman")
        for move in self:
            value = False
            if allowed and isinstance(move.id, int) and move.id > 0:
                try:
                    move.check_access("read")
                    company_id = move.env.company.id
                    if move.company_id.id == company_id and move.move_type == "out_invoice":
                        value = _visible_invoice_customer_owner(move, company_id)
                except (AccessError, MissingError):
                    value = False
            move.iw_customer_owner = value

    @api.model_create_multi
    def create(self, vals_list):
        if ("default_iw_customer_owner" in self.env.context
                or any("iw_customer_owner" in vals for vals in vals_list)):
            raise AccessError("Customer Owner is read-only.")
        return super().create(vals_list)

    def write(self, vals):
        if "iw_customer_owner" in vals:
            raise AccessError("Customer Owner is read-only.")
        return super().write(vals)
