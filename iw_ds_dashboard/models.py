import json
from datetime import datetime
from zoneinfo import ZoneInfo

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .calculations import aggregate, working_days
from .layout import snapshot

MANAGER_GROUP = "iw_ds_dashboard.group_ds_dashboard_manager"


class DirectSalesTarget(models.Model):
    _name = "iw.ds.target"
    _description = "Direct Sales Monthly Target"
    _order = "month desc, user_id"

    name = fields.Char(compute="_compute_name", store=True)
    company_id = fields.Many2one("res.company", required=True, default=lambda self: self.env.company)
    currency_id = fields.Many2one(related="company_id.currency_id", readonly=True)
    team_id = fields.Many2one("crm.team", required=True)
    month = fields.Date(required=True, default=lambda self: fields.Date.today().replace(day=1))
    user_id = fields.Many2one("res.users", string="Salesperson (blank = team)")
    level_1 = fields.Monetary(string="LV1")
    level_2 = fields.Monetary(string="LV2")
    level_3 = fields.Monetary(string="LV3")
    level_4 = fields.Monetary(string="LV4")

    @api.depends("month", "team_id.name", "user_id.name")
    def _compute_name(self):
        for record in self:
            record.name = f"{record.month or ''} · {record.user_id.name or record.team_id.name or ''}"

    @api.constrains("month", "company_id", "team_id", "user_id", "level_1", "level_2", "level_3", "level_4")
    def _check_target(self):
        for record in self:
            if record.month.day != 1:
                raise ValidationError("Use the first day of the target month.")
            levels = [record[f"level_{i}"] for i in range(1, 5)]
            if any(value < 0 for value in levels):
                raise ValidationError("Targets cannot be negative; zero means not set.")
            configured = [value for value in levels if value > 0]
            if configured != sorted(configured):
                raise ValidationError("Target levels must be in ascending order.")
            if record.team_id.company_id and record.team_id.company_id != record.company_id:
                raise ValidationError("Target company and sales team must agree.")
            if record.user_id and record.user_id not in record.team_id.member_ids:
                raise ValidationError("The salesperson must be a member of this sales team.")
            domain = [("id", "!=", record.id), ("month", "=", record.month),
                      ("company_id", "=", record.company_id.id), ("team_id", "=", record.team_id.id),
                      ("user_id", "=", record.user_id.id or False)]
            if self.search_count(domain, limit=1):
                raise ValidationError("A target already exists for this month, company, team and salesperson.")


class DirectSalesCalendar(models.Model):
    _name = "iw.ds.calendar"
    _description = "Direct Sales Monthly Working Calendar"
    _order = "month desc"

    name = fields.Char(compute="_compute_name", store=True)
    company_id = fields.Many2one("res.company", required=True, default=lambda self: self.env.company)
    month = fields.Date(required=True, default=lambda self: fields.Date.today().replace(day=1))
    ready = fields.Boolean(string="Use this calendar", default=False)
    exception_ids = fields.One2many("iw.ds.calendar.exception", "calendar_id", string="Working day exceptions")
    notes = fields.Text()

    @api.depends("month", "company_id.name")
    def _compute_name(self):
        for record in self:
            record.name = f"{record.month or ''} · {record.company_id.name or ''}"

    @api.constrains("month", "company_id")
    def _check_month(self):
        for record in self:
            if record.month.day != 1:
                raise ValidationError("Use the first day of the calendar month.")
            if self.search_count([("id", "!=", record.id), ("company_id", "=", record.company_id.id), ("month", "=", record.month)], limit=1):
                raise ValidationError("A calendar already exists for this company and month.")


class DirectSalesCalendarException(models.Model):
    _name = "iw.ds.calendar.exception"
    _description = "Direct Sales Working Day Exception"
    _order = "date"

    calendar_id = fields.Many2one("iw.ds.calendar", required=True, ondelete="cascade")
    company_id = fields.Many2one(related="calendar_id.company_id", store=True)
    date = fields.Date(required=True)
    name = fields.Char(required=True, string="Reason")
    is_working_day = fields.Boolean(string="Working day", default=False)

    @api.constrains("calendar_id", "date")
    def _check_date(self):
        for record in self:
            if record.date.replace(day=1) != record.calendar_id.month:
                raise ValidationError("The exception must belong to the calendar month.")
            if self.search_count([("id", "!=", record.id), ("calendar_id", "=", record.calendar_id.id), ("date", "=", record.date)], limit=1):
                raise ValidationError("This calendar date already has an exception.")


class SpreadsheetDashboard(models.Model):
    _inherit = "spreadsheet.dashboard"

    iw_ds_enabled = fields.Boolean(string="Direct Sales results", copy=False)
    iw_ds_company_id = fields.Many2one("res.company", copy=False)
    iw_ds_team_id = fields.Many2one("crm.team", copy=False)
    iw_ds_channel_id = fields.Many2one("x_sales_channel", copy=False)
    iw_ds_manager_ids = fields.Many2many("res.users", "iw_ds_dashboard_manager_rel", string="Direct Sales report managers", copy=False)

    @api.constrains("iw_ds_enabled", "iw_ds_company_id", "iw_ds_team_id", "iw_ds_channel_id")
    def _check_ds_configuration(self):
        for record in self.filtered("iw_ds_enabled"):
            if not record.iw_ds_company_id or not record.iw_ds_team_id or not record.iw_ds_channel_id:
                raise ValidationError("Direct Sales report needs an explicit company, team and channel.")
            if record.iw_ds_company_id.currency_id.name != "HKD":
                raise ValidationError("This report version requires HKD company currency.")
            if record.iw_ds_team_id.company_id and record.iw_ds_team_id.company_id != record.iw_ds_company_id:
                raise ValidationError("Report company and sales team must agree.")

    def _iw_ds_sync_allowed_users(self):
        # Private maintenance operation; membership remains controlled by the
        # native CRM team access rules, not by any report RPC parameter.
        for report in self.sudo().filtered("iw_ds_enabled"):
            users = (report.iw_ds_team_id.member_ids | report.iw_ds_manager_ids).filtered(lambda u: u.active and not u.share)
            report.write({"allowed_user_ids": [(6, 0, users.ids)], "group_ids": [(5, 0, 0)]})

    def _iw_ds_payload(self):
        self.ensure_one()
        if self.env.su or not self.env.user.active or self.env.user.share:
            raise AccessError("Direct Sales results require an authenticated authorized user.")
        self.check_access("read")
        # Check actual caller before entering the bounded summary operation.
        config = self.sudo()
        company = config.iw_ds_company_id
        team = config.iw_ds_team_id
        channel = config.iw_ds_channel_id
        members = team.member_ids.filtered(lambda u: u.active and not u.share)
        caller_id = self.env.uid
        if (not config.iw_ds_enabled or not company or not team or not channel
                or company != self.env.company or company not in self.env.user.company_ids
                or caller_id not in (members | config.iw_ds_manager_ids).ids):
            raise AccessError("Direct Sales results are not available for this user or company.")
        if company.currency_id.name != "HKD":
            raise UserError("Direct Sales results require HKD company currency.")

        now = datetime.now(ZoneInfo("Asia/Hong_Kong"))
        today, month = now.date(), now.date().replace(day=1)
        # Fixed company + Direct Sales channel + posted documents + current
        # Invoice Date period. No caller-supplied IDs, domains or dates.
        scoped = self.env["account.move"].with_context(
            {}, allowed_company_ids=[company.id], active_test=False, prefetch_fields=False
        ).sudo()
        moves = scoped.search([
            ("company_id", "=", company.id), ("x_sales_channel_id", "=", channel.id),
            ("state", "=", "posted"), ("move_type", "in", ["out_invoice", "out_refund"]),
            ("invoice_date", ">=", month), ("invoice_date", "<=", today),
        ], order="id", limit=10001)
        if len(moves) > 10000:
            raise UserError("This month exceeds the report limit. Ask the administrator to review report capacity.")
        facts, unresolved = [], False
        for move in moves:
            source = self._iw_ds_source_order(move, company.id)
            if not source:
                unresolved = True
                continue
            # Signed company-currency amount already carries credit-note sign.
            attribution_move = move if move.move_type == "out_invoice" else move.reversed_entry_id
            frozen = attribution_move._iw_attribution_snapshot() if attribution_move else False
            if frozen and source in frozen.order_ids:
                attribution = (frozen.owner_id.id, frozen.creator_id.id)
            else:
                attribution = (source.user_id.id, source.iw_order_creator_id.id)
            if not all(attribution):
                unresolved = True
                continue
            facts.append((*attribution, move.amount_untaxed_signed))
        own, created, total, ranking = aggregate(members.ids, caller_id, facts)

        target_model = self.env["iw.ds.target"].with_context({}, allowed_company_ids=[company.id]).sudo()
        target_records = target_model.search([
            ("company_id", "=", company.id), ("team_id", "=", team.id), ("month", "=", month),
            ("user_id", "in", [False, caller_id]),
        ])
        def levels(uid):
            records = target_records.filtered(lambda record: (record.user_id.id or False) == uid)
            if len(records) > 1:
                raise UserError("Duplicate monthly targets require administrator correction.")
            return [records[f"level_{i}"] if records else 0 for i in range(1, 5)]

        calendar = self.env["iw.ds.calendar"].with_context({}, allowed_company_ids=[company.id]).sudo().search([
            ("company_id", "=", company.id), ("month", "=", month), ("ready", "=", True),
        ])
        if len(calendar) > 1:
            raise UserError("Duplicate working calendars require administrator correction.")
        working_total = working_elapsed = time_pass = None
        if calendar:
            exceptions = {record.date: record.is_working_day for record in calendar.exception_ids}
            working_total, working_elapsed, time_pass = working_days(month, today, exceptions)
        names = {member.id: member.name for member in members}
        # Only the approved scalar summaries and team names leave this helper.
        channel_label = (channel.x_name or "").strip()
        team_label = (team.name or "").strip()
        if not channel_label or not team_label:
            raise ValueError("Dashboard scope labels are missing")
        return {"channel_label": channel_label, "team_label": team_label,
                "viewer_id": caller_id, "viewer_name": self.env.user.name,
                "month_label": f"{month.year}年{month.month}月 · 本月至今",
                "updated": now.strftime("%Y-%m-%d %H:%M"), "own": own, "created": created,
                "team_total": total, "team_targets": levels(False), "own_targets": levels(caller_id),
                "ranking": [(rank, uid, names[uid], amount) for rank, uid, amount in ranking],
                "working_total": working_total, "working_elapsed": working_elapsed,
                "time_pass": time_pass, "unresolved": unresolved}

    def _iw_ds_source_order(self, move, company_id):
        """Private attribution check, called only after caller and scope checks.

        No writes, no Contact-owner/invoice-salesperson fallback. A credit note
        may inherit its original invoice's complete single-SO attribution.
        """
        def direct(document):
            lines = document.invoice_line_ids.filtered(lambda line: line.display_type == "product")
            if not lines:
                return False
            if any(line.company_id.id != company_id or not line.sale_line_ids for line in lines):
                return False
            orders = lines.sale_line_ids.order_id
            if len(orders) != 1 or orders.company_id.id != company_id:
                return False
            return orders

        if move.company_id.id != company_id:
            return False
        own_source = direct(move)
        if move.move_type != "out_refund" or not move.reversed_entry_id:
            return own_source
        original = move.reversed_entry_id
        if original.company_id.id != company_id or original.move_type != "out_invoice":
            return False
        original_source = direct(original)
        if own_source and original_source and own_source != original_source:
            return False
        return original_source

    def _get_serialized_readonly_dashboard(self):
        self.ensure_one()
        if not self.iw_ds_enabled:
            return super()._get_serialized_readonly_dashboard()
        data = self._iw_ds_payload()
        locale = self.env["res.lang"]._get_user_spreadsheet_locale()
        return json.dumps({"snapshot": snapshot(data, locale), "revisions": [],
                           "default_currency": self.env["res.currency"].get_company_currency_for_spreadsheet(),
                           "is_published": self.is_published,
                           "translation_namespace": self._get_dashboard_translation_namespace()})

    def _dashboard_is_empty(self):
        if self.iw_ds_enabled:
            return False
        return super()._dashboard_is_empty()


class CrmTeamMember(models.Model):
    _inherit = "crm.team.member"

    def _iw_ds_refresh_dashboard_membership(self):
        reports = self.env["spreadsheet.dashboard"].sudo().search([("iw_ds_enabled", "=", True)])
        reports._iw_ds_sync_allowed_users()

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        records._iw_ds_refresh_dashboard_membership()
        return records

    def write(self, vals):
        result = super().write(vals)
        if any(key in vals for key in ("user_id", "crm_team_id", "active")):
            self._iw_ds_refresh_dashboard_membership()
        return result

    def unlink(self):
        result = super().unlink()
        self.env["crm.team.member"]._iw_ds_refresh_dashboard_membership()
        return result
