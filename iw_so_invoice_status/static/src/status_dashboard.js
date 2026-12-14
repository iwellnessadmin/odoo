import { Component, onWillStart, onWillUnmount, proxy } from "@odoo/owl";
import { Domain } from "@web/core/domain";
import { serializeDateTime } from "@web/core/l10n/dates";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useBus, useService } from "@web/core/utils/hooks";
import { SearchModel } from "@web/search/search_model";
import {
    DashboardListRenderer,
    dashboardListView,
} from "@sale/views/dashboard_list_view/dashboard_list_view";

const DATE_RANGES = [7, 14, 30, 60];
const DATE_FILTER = "iw_dashboard_date_range";
const SO_CARD_FILTER = "iw_so_dashboard_card";
const SO_CARDS = [
    {key: "Sales Order", label: _t("Sales Order"), style: "background:#fce7d6;color:#8b470b"},
    {key: "Draft Invoice", label: _t("Draft Invoice"), style: "background:#e6ddf5;color:#51358a"},
    {key: "Posted Invoice", label: _t("Posted Invoice"), style: "background:#d7eff2;color:#135c68"},
];

export function hongKongToday() {
    return luxon.DateTime.now().setZone("Asia/Hong_Kong").startOf("day");
}

export function datetimeRange(field, start, end) {
    return [[field, ">=", serializeDateTime(start)], [field, "<", serializeDateTime(end)]];
}

export class DashboardSearchModel extends SearchModel {
    get selectedDateRange() {
        return this.context[DATE_FILTER];
    }

    setDashboardFilter(name, filter) {
        const blocked = this.blockNotification;
        this.blockNotification = true;
        try {
            const groups = new Set(Object.values(this.searchItems)
                .filter(item => item.type === "filter" && item.name === name)
                .map(item => item.groupId));
            for (const groupId of groups) {
                this.deactivateGroup(groupId);
            }
            this._reset();
            if (filter) {
                this.createNewFilters([{name, invisible: "True", ...filter}]);
            }
        } finally {
            this.blockNotification = blocked;
        }
        return this._notify();
    }

    setDateRange(days) {
        if (!DATE_RANGES.includes(days)) {
            return;
        }
        if (this.selectedDateRange === days) {
            return this.setDashboardFilter(DATE_FILTER);
        }
        const today = hongKongToday();
        const start = today.minus({days: days - 1});
        const end = today.plus({days: 1});
        return this.setDashboardFilter(DATE_FILTER, {
            description: _t("Last %s days", days),
            domain: new Domain(this.dateRangeDomain(start, end)).toString(),
            context: {[DATE_FILTER]: days},
        });
    }
}

export class DateRangeButtons extends Component {
    static template = "iw_so_invoice_status.DateRangeButtons";

    setup() {
        this.ranges = DATE_RANGES;
        const model = this.env.searchModel;
        this.state = proxy({days: model.selectedDateRange});
        useBus(model, "update", () => { this.state.days = model.selectedDateRange; });
    }

    onDateClick(event) {
        return this.env.searchModel.setDateRange(Number(event.currentTarget.dataset.days));
    }
}

export class OrderStatusSearchModel extends DashboardSearchModel {
    get selectedCard() {
        return this.context[SO_CARD_FILTER];
    }

    get dashboardDomain() {
        return super.domain;
    }

    get domain() {
        const status = this.selectedCard;
        const cardDomain = status ? [["iw_so_invoice_status", "in", [status]]] : [];
        return Domain.and([this.dashboardDomain, cardDomain]).toList();
    }

    setCard(key) {
        const card = SO_CARDS.find(card => card.key === key);
        if (!card) {
            return;
        }
        return this.setDashboardFilter(SO_CARD_FILTER, key === this.selectedCard ? null : {
            description: card.label,
            domain: "[]",
            context: {[SO_CARD_FILTER]: key},
        });
    }

    dateRangeDomain(start, end) {
        return datetimeRange("date_order", start, end);
    }
}

export class InvoiceStatusDashboard extends Component {
    static template = "iw_so_invoice_status.Dashboard";
    static components = {DateRangeButtons};

    setup() {
        this.orm = useService("orm");
        this.cards = SO_CARDS;
        this.state = proxy({ counts: null, loading: true, error: false, card: null });
        this.generation = 0;
        this.destroyed = false;
        this.scopeKey = null;
        useBus(this.env.searchModel, "update", () => this.loadCounts());
        useBus(this.env.bus, "reload", () => this.loadCounts(true));
        onWillStart(() => { this.loadCounts(); });
        onWillUnmount(() => {
            this.destroyed = true;
            this.generation++;
        });
    }

    async loadCounts(force = false) {
        const model = this.env.searchModel;
        this.state.card = model.selectedCard;
        const domain = model.dashboardDomain;
        const context = {...model.context};
        delete context[SO_CARD_FILTER];
        const key = JSON.stringify([domain, context]);
        if (!force && this.scopeKey === key && !this.state.error) {
            return;
        }
        this.scopeKey = key;
        const generation = ++this.generation;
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

    onCardClick(event) {
        return this.env.searchModel.setCard(event.currentTarget.dataset.card);
    }
}

export class InvoiceStatusListRenderer extends DashboardListRenderer {
    static components = {
        ...DashboardListRenderer.components,
        Dashboard: InvoiceStatusDashboard,
    };
}

registry.category("views").add("iw_so_status_list", Object.assign(
    Object.create(dashboardListView), {
        Renderer: InvoiceStatusListRenderer, SearchModel: OrderStatusSearchModel,
    }
));
