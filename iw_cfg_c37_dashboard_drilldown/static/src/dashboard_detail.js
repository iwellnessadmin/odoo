/** @odoo-module **/
import { useEffect, proxy } from "@odoo/owl";
import { patch } from "@web/core/utils/patch";
import { SpreadsheetDashboardAction } from "@spreadsheet_dashboard/bundle/dashboard_action/dashboard_action";

patch(SpreadsheetDashboardAction.prototype, {
    setup() {
        super.setup(...arguments);
        this.iwDsDrilldown = proxy({ id: null, eligible: false, busy: false });
        useEffect(() => {
            const id = this.activeDashboardId();
            let alive = true;
            Object.assign(this.iwDsDrilldown, { id, eligible: false, busy: false });
            if (Number.isInteger(id) && id > 0) {
                this.orm.call("spreadsheet.dashboard", "iw_ds_detail_available", [[id]])
                    .then((allowed) => {
                        if (alive && this.activeDashboardId() === id) {
                            this.iwDsDrilldown.eligible = allowed === true;
                        }
                    })
                    .catch(() => {
                        if (alive) this.iwDsDrilldown.eligible = false;
                    });
            }
            return () => { alive = false; };
        });
    },
    async iwDsOpenDetail() {
        const id = this.activeDashboardId();
        if (!this.iwDsDrilldown.eligible || this.iwDsDrilldown.id !== id || this.iwDsDrilldown.busy) {
            return;
        }
        this.iwDsDrilldown.busy = true;
        try {
            // The server re-validates all authorization and the transaction census.
            const action = await this.orm.call(
                "spreadsheet.dashboard", "action_iw_team_revenue_drilldown", [[id]]
            );
            if (this.activeDashboardId() === id) {
                await this.actionService.doAction(action);
            }
        } finally {
            if (this.iwDsDrilldown.id === id) this.iwDsDrilldown.busy = false;
        }
    },
});
