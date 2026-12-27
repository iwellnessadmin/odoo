{
    "author": "iWellness",
    "name": "iWellness Sales Order Invoice Status",
    "version": "20.0.1.5.6",
    "depends": ["sale", "sale_stock", "mail"],
    "license": "LGPL-3",
    "installable": True,
    "auto_install": False,
    "data": [
        "security/attribution_groups.xml",
        "security/ir.access.csv",
        "views/attribution_views.xml",
        "views/posted_delivery_views.xml",
        "views/invoice_review.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "iw_so_invoice_status/static/src/status_dashboard.js",
            "iw_so_invoice_status/static/src/status_dashboard.xml",
            "iw_so_invoice_status/static/src/invoice_dashboard.js",
            "iw_so_invoice_status/static/src/invoice_dashboard.xml",
            "iw_so_invoice_status/static/src/order_creator_field.js",
        ],
    },
}
