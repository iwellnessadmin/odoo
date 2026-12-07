"""Read-only native Spreadsheet data sources; no generated layout or snapshots.

The existing bounded results service remains the authority for attribution and
audience checks. Private figures are computed in the actual requester's context.
There are no financial IDs or user-selectable attribution parameters here.
"""
from odoo import api, fields, models, tools
from odoo.exceptions import AccessError, ValidationError


class NativeSummary(models.Model):
    _name = "iw.ds.native.summary"
    _description = "Direct Sales approved viewer summary"
    _auto = False
    _rec_name = "viewer_name"

    report_id = fields.Many2one("spreadsheet.dashboard", readonly=True)
    company_id = fields.Many2one("res.company", readonly=True)
    viewer_name = fields.Char(compute="_compute_results", compute_sudo=False)
    month_label = fields.Char(compute="_compute_results", compute_sudo=False)
    updated = fields.Char(compute="_compute_results", compute_sudo=False)
    own_sales = fields.Float(compute="_compute_results", compute_sudo=False)
    creator_sales = fields.Float(compute="_compute_results", compute_sudo=False)
    team_sales = fields.Float(compute="_compute_results", compute_sudo=False)
    team_level_1 = fields.Float(compute="_compute_results", compute_sudo=False)
    team_level_2 = fields.Float(compute="_compute_results", compute_sudo=False)
    team_level_3 = fields.Float(compute="_compute_results", compute_sudo=False)
    team_level_4 = fields.Float(compute="_compute_results", compute_sudo=False)
    own_level_1 = fields.Float(compute="_compute_results", compute_sudo=False)
    own_level_2 = fields.Float(compute="_compute_results", compute_sudo=False)
    own_level_3 = fields.Float(compute="_compute_results", compute_sudo=False)
    own_level_4 = fields.Float(compute="_compute_results", compute_sudo=False)
    calendar_ready = fields.Boolean(compute="_compute_results", compute_sudo=False)
    working_total = fields.Integer(compute="_compute_results", compute_sudo=False)
    working_elapsed = fields.Integer(compute="_compute_results", compute_sudo=False)
    unresolved = fields.Boolean(compute="_compute_results", compute_sudo=False)
    member_count = fields.Integer(compute="_compute_results", compute_sudo=False)

    def init(self):
        tools.drop_view_if_exists(self.env.cr, self._table)
        self.env.cr.execute("""
            CREATE VIEW iw_ds_native_summary AS
            SELECT id, id AS report_id, iw_ds_company_id AS company_id
            FROM spreadsheet_dashboard WHERE iw_ds_enabled
        """)

    @api.depends_context("uid", "company")
    def _compute_results(self):
        for row in self:
            row.check_access("read")
            data = row.report_id._iw_ds_payload()
            for key in ("viewer_name", "month_label", "updated", "unresolved"):
                row[key] = data[key]
            row.own_sales = data["own"]
            row.creator_sales = data["created"]
            row.team_sales = data["team_total"]
            for level in range(1, 5):
                row[f"team_level_{level}"] = data["team_targets"][level - 1]
                row[f"own_level_{level}"] = data["own_targets"][level - 1]
            row.calendar_ready = data["working_total"] is not None
            row.working_total = data["working_total"] or 0
            row.working_elapsed = data["working_elapsed"] or 0
            row.member_count = len(data["ranking"])


class NativeMember(models.Model):
    _name = "iw.ds.native.member"
    _description = "Direct Sales approved team owner totals"
    _auto = False
    _rec_name = "member_name"

    report_id = fields.Many2one("spreadsheet.dashboard", readonly=True)
    company_id = fields.Many2one("res.company", readonly=True)
    user_id = fields.Many2one("res.users", readonly=True)
    member_name = fields.Char(readonly=True)
    owner_sales = fields.Float(compute="_compute_results", compute_sudo=False)
    sales_rank = fields.Integer(compute="_compute_results", compute_sudo=False)

    def init(self):
        tools.drop_view_if_exists(self.env.cr, self._table)
        # Pair source and membership IDs without renumbering surviving rows.
        # The source bound keeps this integer exact in native JavaScript clients.
        self.env['spreadsheet.dashboard'].search([
            ('iw_ds_enabled', '=', True)
        ])._iw_ds_check_native_id_range()
        self.env.cr.execute("""
            CREATE VIEW iw_ds_native_member AS
            SELECT ((d.id::bigint << 32) | m.id::bigint) AS id,
                   d.id AS report_id, d.iw_ds_company_id AS company_id,
                   u.id AS user_id, p.name AS member_name
            FROM spreadsheet_dashboard d
            JOIN crm_team_member m ON m.crm_team_id = d.iw_ds_team_id AND m.active
            JOIN res_users u ON u.id = m.user_id AND u.active AND NOT u.share
            JOIN res_partner p ON p.id = u.partner_id
            WHERE d.iw_ds_enabled
        """)

    @api.depends_context("uid", "company")
    def _compute_results(self):
        self.check_access("read")
        for report in self.report_id:
            data = report._iw_ds_payload()
            members = {uid: (rank, amount) for rank, uid, name, amount in data["ranking"]}
            for row in self.filtered(lambda r: r.report_id == report):
                if row.user_id.id not in members:
                    raise AccessError("Team membership changed; reload the dashboard.")
                row.sales_rank, row.owner_sales = members[row.user_id.id]


class SpreadsheetDashboard(models.Model):
    _inherit = "spreadsheet.dashboard"

    iw_ds_native_source_id = fields.Many2one(
        "spreadsheet.dashboard", string="Direct Sales native data source",
        domain=[("iw_ds_enabled", "=", True)], copy=False,
    )

    @api.constrains('iw_ds_enabled')
    def _iw_ds_check_native_id_range(self):
        for source in self.filtered('iw_ds_enabled'):
            if not 0 < source.id < 2 ** 21:
                raise ValidationError(
                    'Direct Sales source ID exceeds the native spreadsheet safe-integer range.'
                )

    def _iw_ds_sync_allowed_users(self):
        result = super()._iw_ds_sync_allowed_users()
        for source in self.sudo().filtered("iw_ds_enabled"):
            native = self.sudo().search([("iw_ds_native_source_id", "=", source.id)])
            native.write({
                "allowed_user_ids": [(6, 0, source.allowed_user_ids.ids)],
                "group_ids": [(5, 0, 0)],
                "company_ids": [(6, 0, [source.iw_ds_company_id.id])],
            })
        return result
