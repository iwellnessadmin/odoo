import { Component, onWillStart, onWillUnmount, proxy } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useBus, useService } from "@web/core/utils/hooks";
import { ListRenderer } from "@web/views/list/list_renderer";
import { listView } from "@web/views/list/list_view";
import { SelectionField, selectionField } from "@web/views/fields/selection/selection_field";
import { Domain } from "@web/core/domain";
import { _t } from "@web/core/l10n/translation";
import { DashboardSearchModel, DateRangeButtons, datetimeRange, hongKongToday } from "./status_dashboard";

const CARD_FILTER = "iw_fw03_dashboard_card";
const RECEIVED_PAYMENT_STATES = ["in_payment", "paid"];
const RECEIVED_PAYMENT_LABEL = _t("In Payment / Paid");
const CARDS = [
    {key: "draft", label: _t("Draft"), style: "background:#d7edf8;color:#235c80"},
    {key: "posted", label: _t("Posted"), style: "background:#fae7d6;color:#83501c"},
    {key: "not_paid", label: _t("Not Paid"), style: "background:#f8dfe1;color:#872d36"},
    {key: "partial", label: _t("Partially Paid"), style: "background:#fff1c1;color:#756016"},
    {key: "paid", label: RECEIVED_PAYMENT_LABEL, style: "background:#dff1e1;color:#286638"},
    {key: "total", label: _t("Total"), style: "background:#e5ddf4;color:#563b81"},
];

const TILE_DOMAINS = new Map([
    ["total", []],
    ["draft", [["state", "=", "draft"]]],
    ["posted", [
        ["state", "=", "posted"],
        ["payment_state", "not in", ["partial", ...RECEIVED_PAYMENT_STATES]],
    ]],
    ["not_paid", [["state", "=", "posted"], ["payment_state", "=", "not_paid"]]],
    ["partial", [["state", "=", "posted"], ["payment_state", "=", "partial"]]],
    ["paid", [["state", "=", "posted"], ["payment_state", "in", RECEIVED_PAYMENT_STATES]]],
]);

class SalesInvoicePaymentStatus extends SelectionField {
    get string() {
        if (RECEIVED_PAYMENT_STATES.includes(this.value)) {
            return RECEIVED_PAYMENT_LABEL;
        }
        return super.string;
    }
}

registry.category("fields").add("iw_sales_invoice_payment_status", {
    ...selectionField,
    component: SalesInvoicePaymentStatus,
    supportedTypes: ["selection"],
});

function hasInvoiceDateFilter(node) {
    if (!Array.isArray(node)) {
        return false;
    }
    if (node.length === 3 && typeof node[0] === "string" &&
        typeof node[1] === "string" && !["&", "|", "!"].includes(node[0])) {
        return node[0] === "invoice_date" || node[0].startsWith("invoice_date.");
    }
    return node.some(hasInvoiceDateFilter);
}

function hybridDomain() {
    const today = hongKongToday();
    return ["|", ["payment_state", "!=", "paid"], "&",
        ["invoice_date", ">=", today.minus({days: 29}).toISODate()],
        ["invoice_date", "<=", today.toISODate()]];
}

export class InvoiceSearchModel extends DashboardSearchModel {
    get selectedCard() {
        const key = super.context.iw_fw03_card;
        return TILE_DOMAINS.has(key) ? key : "total";
    }

    get dashboardDomain() {
        const base = super.domain;
        if (super.context.iw_fw03_all_invoice_dates === true || hasInvoiceDateFilter(base)) {
            return base;
        }
        return Domain.and([base, hybridDomain()]).toList();
    }

    get domain() {
        return Domain.and([this.dashboardDomain, TILE_DOMAINS.get(this.selectedCard)]).toList();
    }

    setCard(key) {
        const card = CARDS.find(card => card.key === key);
        if (!card || key === this.selectedCard) {
            return;
        }
        return this.setDashboardFilter(CARD_FILTER, key === "total" ? null : {
            description: card.label,
            domain: "[]",
            context: {iw_fw03_card: key},
        });
    }

    dateRangeDomain(start, end) {
        // Odoo leaves Invoice Date empty on a draft until it is posted.
        return Domain.or([
            [["invoice_date", ">=", start.toISODate()], ["invoice_date", "<", end.toISODate()]],
            [["state", "=", "draft"], ["invoice_date", "=", false], ...datetimeRange("create_date", start, end)],
        ]).toList();
    }
}

export class SalesInvoiceDashboard extends Component {
    static template = "iw_so_invoice_status.SalesInvoiceDashboard";
    static components = {DateRangeButtons};

    setup() {
        this.orm = useService("orm");
        this.state = proxy({ counts: null, loading: true, error: false, card: "total" });
        this.generation = 0;
        this.destroyed = false;
        this.scopeKey = null;
        this.cards = CARDS;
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
        delete context.iw_fw03_card;
        const key = JSON.stringify([domain, context]);
        if (!force && key === this.scopeKey && !this.state.error) {
            return;
        }
        this.scopeKey = key;
        const generation = ++this.generation;
        this.state.loading = true;
        this.state.error = false;
        this.state.counts = null;
        try {
            const counts = await this.orm.call(
                "account.move", "iw_get_sales_invoice_counts", [domain], {context}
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

    count(key) {
        return this.state.counts ? this.state.counts[key] : "—";
    }

    onCardClick(event) {
        return this.env.searchModel.setCard(event.currentTarget.dataset.card);
    }
}

export class SalesInvoiceListRenderer extends ListRenderer {
    static template = "iw_so_invoice_status.SalesInvoiceListRenderer";
    static components = {...ListRenderer.components, SalesInvoiceDashboard};
}

registry.category("views").add("iw_sales_invoice_list", Object.assign(
    Object.create(listView), {Renderer: SalesInvoiceListRenderer, SearchModel: InvoiceSearchModel}
));
