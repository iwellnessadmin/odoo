from odoo import api, fields, models
from odoo.exceptions import AccessError, MissingError, UserError
from odoo.tools import html2plaintext


_SNAPSHOT_TOKEN = object()
_SNAPSHOT_FIELD = "iw_invoice_review_snapshot"
_REPORT_NAME = "iw_so_invoice_status.report_iw_invoice_review"
_REVIEW_FIELDS = (
    "so_number", "shipping_address", "pricelist", "delivery_date", "delivery_period",
    "delivery_method", "payment_method", "customer_owner", "order_creator",
    "sales_channel", "delivery_notes",
)


def _order_label(order, name):
    field = order._fields.get(name)
    if not field or not order[name]:
        return ""
    value = order[name]
    if field.type == "selection":
        return dict(field._description_selection(order.env)).get(value, "")
    if field.type == "many2one":
        return value.display_name
    if field.type == "html":
        return html2plaintext(value)
    return value


class AccountMove(models.Model):
    _inherit = "account.move"

    iw_invoice_review_snapshot = fields.Json(readonly=True, copy=False, groups="base.group_system")
    iw_review_ready = fields.Boolean(compute="_compute_iw_review_fields")
    iw_review_so_number = fields.Char(string="SO Number", compute="_compute_iw_review_fields")
    iw_review_shipping_address = fields.Text(string="Review Delivery Address", compute="_compute_iw_review_fields")
    iw_review_pricelist = fields.Char(string="Pricelist", compute="_compute_iw_review_fields")
    iw_review_delivery_date = fields.Char(string="Review Delivery Date", compute="_compute_iw_review_fields")
    iw_review_delivery_period = fields.Char(string="Delivery Period", compute="_compute_iw_review_fields")
    iw_review_delivery_method = fields.Char(string="Delivery Method", compute="_compute_iw_review_fields")
    iw_review_payment_method = fields.Char(string="Payment Method", compute="_compute_iw_review_fields")
    iw_review_customer_owner = fields.Char(string="Review Customer Owner", compute="_compute_iw_review_fields")
    iw_review_order_creator = fields.Char(string="Review Order Creator", compute="_compute_iw_review_fields")
    iw_review_sales_channel = fields.Char(string="Sales Channel", compute="_compute_iw_review_fields")
    iw_review_delivery_notes = fields.Text(string="Delivery Notes", compute="_compute_iw_review_fields")
    iw_invoice_delivery_count = fields.Integer(compute="_compute_iw_invoice_delivery_count")

    @api.depends_context("uid", "company")
    @api.depends(
        "move_type", "state", "company_id",
        "invoice_line_ids.sale_line_ids.order_id.picking_ids.location_dest_id.usage",
    )
    def _compute_iw_invoice_delivery_count(self):
        for move in self:
            move.iw_invoice_delivery_count = len(move._iw_invoice_delivery_pickings())

    def _iw_invoice_delivery_pickings(self):
        self.ensure_one()
        pickings = self.env["stock.picking"]
        if (
            not self.env.user.has_group("sales_team.group_sale_salesman")
            or not self.has_access("read") or not pickings.has_access("read")
            or self.move_type != "out_invoice" or self.state != "posted"
            or self.company_id != self.env.company
        ):
            return pickings

        source_orders, complete = self._iw_source_orders()
        if not complete:
            return pickings
        orders = source_orders.with_env(self.env).filtered(lambda order: order.has_access("read"))
        if not orders:
            return pickings
        return pickings.search([
            ("sale_id", "in", orders.ids),
            ("company_id", "=", self.company_id.id),
            ("location_dest_id.usage", "=", "customer"),
        ])

    def action_iw_view_invoice_deliveries(self):
        pickings = self._iw_invoice_delivery_pickings()
        if not pickings:
            raise UserError(self.env._("No delivery orders are available for this invoice."))
        action = pickings[0].sale_id._get_action_view_picking(pickings)
        action["name"] = self.env._("Delivery Orders")
        action["context"].update(create=False, edit=False, delete=False)
        return action

    @api.depends_context("uid", "company", "lang")
    @api.depends(
        "move_type", "company_id", "state", "delivery_date", "iw_invoice_review_snapshot",
        "invoice_line_ids.sale_line_ids.order_id.write_date",
        "invoice_line_ids.sale_line_ids.order_id.partner_shipping_id.write_date",
    )
    def _compute_iw_review_fields(self):
        for move in self:
            review = move._iw_invoice_review_data()
            move.iw_review_ready = bool(review)
            for key in _REVIEW_FIELDS:
                move["iw_review_" + key] = review.get(key) or False

    def _iw_collect_review_data(self, order):
        self.ensure_one()
        shipping = order.partner_shipping_id
        delivery_date = order["x_studio_delivery_date"] if "x_studio_delivery_date" in order._fields else False
        if not delivery_date and order.commitment_date:
            delivery_date = fields.Datetime.context_timestamp(order, order.commitment_date).date()
        delivery_date = delivery_date or self.delivery_date
        attribution = self._iw_attribution_snapshot() if self.state == "posted" else False
        owner = attribution.owner_id.with_env(order.env) if attribution else order.user_id
        creator = attribution.creator_id.with_env(order.env) if attribution else order.iw_order_creator_id
        return {
            "so_number": order.name,
            "shipping_address": "\n".join(filter(None, [
                shipping.name,
                shipping._display_address(without_name=True) if shipping else "",
            ])),
            "pricelist": order.pricelist_id.display_name or "",
            "delivery_date": delivery_date.strftime("%d-%m-%Y") if delivery_date else "",
            "delivery_period": _order_label(order, "x_studio_delivery_period"),
            "delivery_method": _order_label(order, "x_delivery_method"),
            "payment_method": _order_label(order, "x_planned_payment_method"),
            "customer_owner": owner.name or "",
            "order_creator": creator.name or "",
            "sales_channel": _order_label(order, "x_sales_channel_id"),
            "delivery_notes": _order_label(order, "x_studio_delivery_notes"),
        }

    def _iw_invoice_review_data(self):
        self.ensure_one()
        move = self.with_user(self.env.user)
        if move.env.user.share or not move.has_access("read"):
            return {}
        if (
            move.move_type != "out_invoice" or move.state not in ("draft", "posted")
            or move.company_id != move.env.company
        ):
            return {}
        try:
            orders, complete = move._iw_source_orders()
            if not complete or len(orders) != 1:
                return {}
            order = orders.with_env(move.env)
            if not order.has_access("read"):
                return {}
            if move.state == "posted":
                frozen = move.sudo().iw_invoice_review_snapshot
                if frozen:
                    return frozen
            return move._iw_collect_review_data(order)
        except (AccessError, MissingError):
            return {}

    @api.model_create_multi
    def create(self, vals_list):
        if ("default_" + _SNAPSHOT_FIELD) in self.env.context or any(
            _SNAPSHOT_FIELD in values for values in vals_list
        ):
            raise AccessError(self.env._("The sales order review snapshot is captured when posting."))
        return super().create(vals_list)

    def write(self, vals):
        if _SNAPSHOT_FIELD in vals and self.env.context.get("iw_review_capture") is not _SNAPSHOT_TOKEN:
            raise AccessError(self.env._("The sales order review snapshot is captured when posting."))
        return super().write(vals)

    def _post(self, soft=True):
        outgoing = self.filtered(lambda move: move.move_type == "out_invoice" and move.state == "draft")
        posted = super()._post(soft=soft)
        for move in (outgoing & posted).sudo().filtered(lambda move: move.state == "posted"):
            orders, complete = move._iw_source_orders()
            if complete and len(orders) == 1:
                move.with_context(iw_review_capture=_SNAPSHOT_TOKEN).write({
                    _SNAPSHOT_FIELD: move._iw_collect_review_data(orders),
                })
        return posted

    def _iw_check_review_action(self, draft_only=False):
        self.ensure_one()
        self.check_access("read")
        if not self.env.user.has_group("sales_team.group_sale_salesman") or not self._iw_invoice_review_data():
            raise AccessError(self.env._("You need access to this invoice and its source sales order."))
        if draft_only and self.state != "draft":
            raise UserError(self.env._("Use the posted invoice sending action for this invoice."))

    def action_iw_preview_invoice_review(self):
        self._iw_check_review_action()
        return {
            "type": "ir.actions.act_url",
            "url": f"/report/html/{_REPORT_NAME}/{self.id}",
            "target": "new",
        }

    def action_iw_print_invoice_review(self):
        self._iw_check_review_action()
        return self.env.ref("iw_so_invoice_status.action_iw_invoice_review_pdf").report_action(self)

    def action_iw_prepare_draft_invoice_email(self):
        self._iw_check_review_action(draft_only=True)
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Email Draft Invoice"),
            "res_model": "mail.compose.message",
            "view_mode": "form",
            "target": "new",
            "context": {
                "default_model": self._name,
                "default_res_ids": self.ids,
                "default_template_id": self.env.ref("iw_so_invoice_status.mail_template_iw_draft_invoice").id,
                "default_composition_mode": "comment",
                "default_notify_skip_followers": True,
            },
        }


class InvoiceReviewReport(models.AbstractModel):
    _name = "report." + _REPORT_NAME
    _description = "Sales Order Invoice Review Report"

    @api.model
    def _get_report_values(self, docids, data=None):
        docs = self.env["account.move"].with_user(self.env.user).browse(docids).exists()
        docs.check_access("read")
        if not docs or len(docs) != len(docids) or any(not move._iw_invoice_review_data() for move in docs):
            raise AccessError(self.env._("You need access to the invoice and its source sales order."))
        return {"doc_ids": docs.ids, "doc_model": "account.move", "docs": docs}
