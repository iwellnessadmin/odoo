/** @odoo-module **/
import { SaleLabelTextField } from "@sale/js/sale_label_text/sale_label_text";
import { Domain } from "@web/core/domain";
import { patch } from "@web/core/utils/patch";

patch(SaleLabelTextField.prototype, {
    get productDomain() {
        const native = super.productDomain;
        const order = this.props.record.model.root;
        if (order.resModel !== "sale.order" || !order.data.eligibility_enforced) {
            return native;
        }
        const channel = order.data.eligibility_channel_id;
        // Match the active selected channel, not some other active membership.
        const extra = channel?.id
            ? [["allowed_sale_channel_ids", "any", [["id", "=", channel.id], ["active", "=", true]]]]
            : [["id", "=", false]];
        return Domain.and([native, extra]).toList();
    },
});
