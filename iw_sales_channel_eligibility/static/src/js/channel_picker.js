/** @odoo-module **/
import { SaleLabelTextField } from "@sale/js/sale_label_text/sale_label_text";
import { SaleOrderLineProductField } from "@sale/js/sale_product_field/sale_product_field";
import { Domain } from "@web/core/domain";
import { patch } from "@web/core/utils/patch";

export function iwChannelDomain(native, root, variant = false) {
    if (root.resModel !== "sale.order" || !root.data.iw_sale_channel_eligibility_enabled) {
        return native;
    }
    const channel = root.data.x_sales_channel_id;
    const field = variant
        ? "product_tmpl_id.x_studio_allowed_sales_channels_1"
        : "x_studio_allowed_sales_channels_1";
    const extra = Number.isInteger(channel?.id) && channel.id > 0
        ? [[field, "in", [channel.id]]]
        : [["id", "=", false]];
    return Domain.and([native, extra]).toList();
}

// Primary label picker (including Search More) actually uses product.template.
patch(SaleLabelTextField.prototype, {
    get productDomain() {
        return iwChannelDomain(super.productDomain, this.props.record.model.root);
    },
});

// Optional Product / Product Variant widgets use a dynamic native domain callback.
// Preserve every other native prop (context, update, readonly, configuration, pricing).
patch(SaleOrderLineProductField.prototype, {
    get m2oProps() {
        const native = super.m2oProps;
        const field = this.props.name;
        if (field !== "product_template_id" && field !== "product_id") {
            return native;
        }
        const root = this.props.record.model.root;
        if (root.resModel !== "sale.order" || !root.data.iw_sale_channel_eligibility_enabled) {
            return native;
        }
        return {
            ...native,
            domain: () => iwChannelDomain(native.domain(), root, field === "product_id"),
        };
    },
});
