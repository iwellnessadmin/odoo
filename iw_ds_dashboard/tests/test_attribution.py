from odoo import Command
from odoo.addons.iw_so_invoice_status.tests.test_order_attribution import TestOrderAttribution
from odoo.tests import tagged


@tagged("post_install", "-at_install", "iw_oc02_dashboard")
class TestDashboardAttribution(TestOrderAttribution):
    def test_posted_dashboard_keeps_each_posting_attribution(self):
        self.company.currency_id = self.env.ref("base.HKD")
        order, invoices = self._make_order_and_two_invoices()
        first, second = invoices
        channel_model = self.env["x_sales_channel"]
        name_field = "x_name" if "x_name" in channel_model._fields else "name"
        channel = channel_model.sudo().create({name_field: "OC02 synthetic dashboard channel"})
        invoices.write({"x_sales_channel_id": channel.id})

        team = self.env["crm.team"].sudo().create({
            "name": "OC02 synthetic dashboard team",
            "company_id": self.company.id,
            "member_ids": [Command.set((self.creator | self.owner).ids)],
        })
        dashboard_group = self.env["spreadsheet.dashboard.group"].sudo().create({"name": "OC02 synthetic dashboards"})
        report = self.env["spreadsheet.dashboard"].sudo().create({
            "name": "OC02 synthetic dashboard",
            "dashboard_group_id": dashboard_group.id,
            "iw_ds_enabled": True,
            "iw_ds_company_id": self.company.id,
            "iw_ds_team_id": team.id,
            "iw_ds_channel_id": channel.id,
        })
        report._iw_ds_sync_allowed_users()
        dashboard = report.with_user(self.owner).with_company(self.company)
        with self.env.cr.savepoint():
            self._handoff(first, self.owner, self.owner)
            first.action_post()
            order.with_user(self.customer_master).write({"user_id": False})
            detached_owner = dashboard._iw_ds_payload()
            self.assertEqual((detached_owner["own"], detached_owner["created"], detached_owner["team_total"]), (0, 100, 100))
            order.with_user(self.customer_master).write({"user_id": self.owner.id})
            before = dashboard._iw_ds_payload()
            self.assertEqual((before["own"], before["created"], before["team_total"]), (0, 100, 100))

            first.button_draft()
            self._handoff(second, self.owner, self.creator)
            second.action_post()
            first.action_post()
            after = dashboard._iw_ds_payload()
            self.assertEqual((after["own"], after["created"], after["team_total"]), (300, 0, 300))
