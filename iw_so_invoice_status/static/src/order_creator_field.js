/** @odoo-module **/

import { Component, proxy, useProps, xml } from "@odoo/owl";
import { Dropdown } from "@web/core/dropdown/dropdown";
import { DropdownItem } from "@web/core/dropdown/dropdown_item";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardFieldProps } from "@web/views/fields/standard_field_props";

export class OrderCreatorField extends Component {
    static components = { Dropdown, DropdownItem };
    props = useProps(standardFieldProps);
    static template = xml`
        <Dropdown t-if="this.canChangeCreator" beforeOpen.bind="this.loadCreators" disabled="this.state.saving">
            <button type="button" t-att-id="this.props.id" class="btn btn-link dropdown-toggle p-0 text-start"
                    t-att-disabled="this.state.saving">
                <t t-out="this.creatorName"/>
            </button>
            <t t-set-slot="content">
                <DropdownItem t-foreach="this.state.creators" t-as="creator" t-key="creator.id"
                              onSelected="this.creatorSelectionHandler(creator.id)">
                    <t t-out="creator.display_name"/>
                </DropdownItem>
            </t>
        </Dropdown>
        <span t-else="" t-out="this.creatorName"/>
    `;

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.state = proxy({ creators: [], saving: false });
    }

    get creator() {
        const value = this.props.record.data[this.props.name];
        return Array.isArray(value) ? { id: value[0], display_name: value[1] } : value;
    }

    get creatorName() {
        return this.creator?.display_name || "";
    }

    get canChangeCreator() {
        const { record } = this.props;
        // This correction is independent of normal write access to the whole order.
        return Boolean(record.resId && record.data.iw_can_change_order_creator);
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

    creatorSelectionHandler(creatorId) {
        return () => this.changeCreator(creatorId);
    }

    async changeCreator(creatorId) {
        if (!this.canChangeCreator || this.state.saving || creatorId === this.creator?.id) {
            return;
        }
        const { record } = this.props;
        this.state.saving = true;
        try {
            if (await record.isDirty()) {
                this.notification.add(_t("Save or discard the current changes before changing Order Creator."), {
                    type: "warning",
                });
                return;
            }
            await this.orm.call("sale.order", "action_iw_set_order_creator", [[record.resId], creatorId], {
                context: record.context,
            });
            if (record === this.props.record) {
                if (record.safeLoad) {
                    await record.safeLoad();
                } else if (!(await record.isDirty())) {
                    await record.load();
                }
            }
        } finally {
            this.state.saving = false;
        }
    }
}

registry.category("fields").add("iw_order_creator", {
    component: OrderCreatorField,
    supportedTypes: ["many2one"],
    fieldDependencies: [{ name: "company_id", type: "many2one" }],
});
