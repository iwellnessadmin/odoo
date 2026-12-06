import { Component, onWillStart, onWillUnmount, proxy } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useBus, useService } from "@web/core/utils/hooks";
import {
    DashboardListRenderer,
    dashboardListView,
} from "@sale/views/dashboard_list_view/dashboard_list_view";

export class InvoiceStatusDashboard extends Component {
    static template = "iw_so_invoice_status.Dashboard";

    setup() {
        this.orm = useService("orm");
        this.state = proxy({ counts: null, loading: true, error: false });
        this.generation = 0;
        this.destroyed = false;
        useBus(this.env.searchModel, "update", () => this.loadCounts());
        useBus(this.env.bus, "reload", () => this.loadCounts());
        onWillStart(() => { this.loadCounts(); });
        onWillUnmount(() => {
            this.destroyed = true;
            this.generation++;
        });
    }

    async loadCounts() {
        const generation = ++this.generation;
        const domain = this.env.searchModel.domain;
        const context = this.env.searchModel.context;
        this.state.loading = true;
        this.state.error = false;
        this.state.counts = null;
        try {
            const counts = await this.orm.call(
                "sale.order", "iw_get_invoice_status_counts", [domain], { context }
            );
            if (!this.destroyed && generation === this.generation) {
                this.state.counts = counts;
                this.state.loading = false;
            }
        } catch {
            if (!this.destroyed && generation === this.generation) {
                this.state.error = true;
                this.state.loading = false;
            }
        }
    }

    count(label) {
        return this.state.counts ? this.state.counts[label] : "—";
    }
}

export class InvoiceStatusListRenderer extends DashboardListRenderer {
    static components = {
        ...DashboardListRenderer.components,
        Dashboard: InvoiceStatusDashboard,
    };
}

registry.category("views").add("iw_so_status_list", Object.assign(
    Object.create(dashboardListView), { Renderer: InvoiceStatusListRenderer }
));
