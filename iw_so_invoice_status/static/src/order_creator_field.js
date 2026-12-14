/** @odoo-module **/

import { Component, proxy, useProps, xml } from "@odoo/owl";
import { saleOrderFormView } from "@sale/views/sale_order_form_view/sale_order_form_view";
import { Dropdown } from "@web/core/dropdown/dropdown";
import { DropdownItem } from "@web/core/dropdown/dropdown_item";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { useSubEnv } from "@web/owl2/utils";
import { standardFieldProps } from "@web/views/fields/standard_field_props";

const creatorToSave = new WeakMap();

class OrderCreatorSaleRecord extends saleOrderFormView.Model.Record {
    async _save(options = {}) {
        const { orderCreator, ...nativeOptions } = options;
        if (!orderCreator) {
            return super._save(options);
        }
        if (orderCreator.orderId !== this.resId) {
            return false;
        }
        if (!Object.keys(this._getChanges()).some((name) => name !== "id")) {
            // A creator-only correction must work even when the user cannot edit the order.
            await this.model.orm.call("sale.order", "action_iw_set_order_creator", [
                [this.resId], orderCreator.creator.id,
            ], { context: this.context });
            await this._load({}, { keepChanges: true });
            return true;
        }
        // Native Save writes any other changes and the Creator in one transaction.
        creatorToSave.set(this, orderCreator.creator.id);
        try {
            return await super._save(nativeOptions);
        } finally {
            creatorToSave.delete(this);
        }
    }
}

class OrderCreatorSaleModel extends saleOrderFormView.Model {
    static Record = OrderCreatorSaleRecord;
}

class OrderCreatorSaleArchParser extends saleOrderFormView.ArchParser {
    parse(xmlDoc, ...args) {
        const method = xmlDoc.querySelector("field[name='x_delivery_method']");
        if (method && xmlDoc.querySelector("field[name='iw_can_amend_delivery_method']")) {
            method.setAttribute(
                "readonly", "locked or (state not in ['draft', 'sent'] and not iw_can_amend_delivery_method)"
            );
        }
        if (xmlDoc.querySelector("field[name='iw_can_amend_confirmed_pricelist']")) {
            for (const pricelist of xmlDoc.querySelectorAll("field[name='pricelist_id'][readonly]")) {
                const original = pricelist.getAttribute("readonly");
                pricelist.setAttribute(
                    "readonly", `(${original}) and not iw_can_amend_confirmed_pricelist`
                );
            }
        }
        return super.parse(xmlDoc, ...args);
    }
}

class OrderCreatorSaleController extends saleOrderFormView.Controller {
    setup() {
        super.setup();
        this.creatorDraft = proxy({ selection: null, saving: false });
        this.creatorNotification = useService("notification");
        useSubEnv({ orderCreatorDraft: this.creatorDraft });
        const indicator = this.statusIndicator;
        this.statusIndicator = {
            props: () => {
                const props = indicator.props();
                return { ...props, isDirty: props.isDirty || Boolean(this.pendingCreator) };
            },
        };
    }

    get pendingCreator() {
        const selection = this.creatorDraft.selection;
        return selection?.orderId === this.model.root?.resId ? selection : null;
    }

    async saveButtonClicked(params = {}) {
        const orderCreator = this.pendingCreator;
        if (!orderCreator) {
            return super.saveButtonClicked(params);
        }
        if (this.creatorDraft.saving) {
            return false;
        }
        this.creatorDraft.saving = true;
        try {
            const saved = await super.saveButtonClicked({ ...params, orderCreator });
            if (saved) {
                this.creatorDraft.selection = null;
            }
            return saved;
        } finally {
            this.creatorDraft.saving = false;
        }
    }

    async onWillSaveRecord(record, changes) {
        const creatorId = creatorToSave.get(record);
        if (creatorId) {
            changes.iw_order_creator_id = creatorId;
        }
        return super.onWillSaveRecord(record, changes);
    }

    async discard(...args) {
        if (this.creatorDraft.saving) {
            return;
        }
        this.creatorDraft.selection = null;
        return super.discard(...args);
    }

    canProceedWithOrder() {
        if (!this.pendingCreator) {
            return true;
        }
        this.creatorNotification.add(_t("Save or discard the Order Creator change first."), { type: "warning" });
        return false;
    }

    beforeLeave(options) {
        return (options?.forceLeave || this.canProceedWithOrder()) && super.beforeLeave(options);
    }

    beforeUnload(event) {
        if (this.pendingCreator) {
            event.preventDefault();
            event.returnValue = "Unsaved changes";
            return;
        }
        return super.beforeUnload(event);
    }

    beforeVisibilityChange(...args) {
        if (!this.pendingCreator) {
            return super.beforeVisibilityChange(...args);
        }
    }

    beforeExecuteActionButton(...args) {
        return this.canProceedWithOrder() && super.beforeExecuteActionButton(...args);
    }

    shouldExecuteAction(...args) {
        return this.canProceedWithOrder() && super.shouldExecuteAction(...args);
    }

    onPagerUpdate(...args) {
        return this.canProceedWithOrder() && super.onPagerUpdate(...args);
    }

    create(...args) {
        return this.canProceedWithOrder() && super.create(...args);
    }
}

registry.category("views").add("iw_sale_order_form", {
    ...saleOrderFormView,
    ArchParser: OrderCreatorSaleArchParser,
    Controller: OrderCreatorSaleController,
    Model: OrderCreatorSaleModel,
});

export class OrderCreatorField extends Component {
    static components = { Dropdown, DropdownItem };
    props = useProps(standardFieldProps);
    static template = xml`
        <Dropdown t-if="this.canChangeCreator" beforeOpen.bind="this.loadCreators" disabled="this.draft.saving">
            <button type="button" t-att-id="this.props.id" class="btn btn-link dropdown-toggle p-0 text-start"
                    t-att-disabled="this.draft.saving">
                <t t-out="this.creatorName"/>
            </button>
            <t t-set-slot="content">
                <DropdownItem t-foreach="this.state.creators" t-as="creator" t-key="creator.id"
                              onSelected="this.creatorSelectionHandler(creator)">
                    <t t-out="creator.display_name"/>
                </DropdownItem>
            </t>
        </Dropdown>
        <span t-else="" t-out="this.creatorName"/>
    `;

    setup() {
        this.orm = useService("orm");
        this.draft = this.env.orderCreatorDraft;
        this.state = proxy({ creators: [] });
    }

    get creator() {
        const value = this.props.record.data[this.props.name];
        return Array.isArray(value) ? { id: value[0], display_name: value[1] } : value;
    }

    get creatorName() {
        const selection = this.draft?.selection;
        const creator = selection && selection.orderId === this.props.record.resId ? selection.creator : this.creator;
        return creator?.display_name || "";
    }

    get canChangeCreator() {
        const { record } = this.props;
        // This correction is independent of normal write access to the whole order.
        return Boolean(this.draft && record.resId && record.data.iw_can_change_order_creator);
    }

    async loadCreators() {
        const { record } = this.props;
        const company = record.data.company_id;
        this.state.creators = await this.orm.searchRead(
            "res.users",
            [["share", "=", false], ["active", "=", true], ["company_ids", "in", [company.id ?? company[0]]]],
            ["display_name"],
            { order: "name, id", context: record.context }
        );
    }

    creatorSelectionHandler(creator) {
        return () => {
            if (this.canChangeCreator && !this.draft.saving) {
                this.draft.selection = creator.id === this.creator?.id
                    ? null : { orderId: this.props.record.resId, creator };
            }
        };
    }
}

registry.category("fields").add("iw_order_creator", {
    component: OrderCreatorField,
    supportedTypes: ["many2one"],
    fieldDependencies: [{ name: "company_id", type: "many2one" }],
});
