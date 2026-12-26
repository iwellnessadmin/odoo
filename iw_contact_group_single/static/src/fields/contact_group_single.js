/** @odoo-module **/
import { Component, onWillStart, useState, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { _t } from "@web/core/l10n/translation";
import { standardFieldProps } from "@web/views/fields/standard_field_props";
import { ROLE_NAMES, singleChoiceIds, validateChoices } from "./group_choice";

class ContactGroupSingle extends Component {
    static template = "iw_contact_group_single.ContactGroupSingle";
    props = useProps(standardFieldProps);
    setup() {
        this.orm = useService("orm");
        this.state = useState({ choices: [], error: "", busy: false });
        onWillStart(async () => {
            try {
                if (this.props.name !== "x_studio_contact_group" ||
                    this.props.record.fields[this.props.name].relation !== "x_contact_group") {
                    throw new Error("Unexpected field binding");
                }
                this.state.choices = validateChoices(await this.orm.searchRead(
                    "x_contact_group", [["x_name", "in", ROLE_NAMES]], ["x_name"], { limit: 4 }
                ));
            } catch (_error) {
                this.state.error = _t("Contact Group configuration unavailable. Contact your administrator.");
            }
        });
    }
    get list() { return this.props.record.data[this.props.name]; }
    get currentIds() { return this.list.resIds; }
    get inconsistent() {
        return this.currentIds.length > 1 ||
            this.currentIds.some((id) => !this.state.choices.some((r) => r.id === id));
    }
    get currentId() { return this.currentIds.length === 1 ? this.currentIds[0] : false; }
    get currentLabel() {
        const row = this.state.choices.find((r) => r.id === this.currentId);
        return row ? row.x_name : "";
    }
    async change(event) {
        if (this.props.readonly || this.state.error || this.state.busy || this.inconsistent) return;
        const next = singleChoiceIds(event.target.value, this.state.choices, this.currentIds);
        this.state.busy = true;
        try {
            // Native Odoo 20 StaticList.set issues one SET command in its mutex.
            // Normal form save and server Automation Rules remain authoritative.
            await this.list.set(next);
        } finally {
            this.state.busy = false;
        }
    }
}
registry.category("fields").add("iw_contact_group_single", {
    component: ContactGroupSingle,
    displayName: _t("Contact Group (single selection)"),
    supportedTypes: ["many2many"],
});
