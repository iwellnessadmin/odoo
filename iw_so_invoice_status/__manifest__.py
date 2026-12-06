{
    "name": "iWellness Sales Order Invoice Status",
    "version": "20.0.1.2.0",
    "depends": ["sale"],
    "license": "LGPL-3",
    "installable": True,
    "auto_install": False,
    "assets": {
        "web.assets_backend": [
            "iw_so_invoice_status/static/src/status_dashboard.js",
            "iw_so_invoice_status/static/src/status_dashboard.xml",
            "iw_so_invoice_status/static/src/invoice_dashboard.js",
            "iw_so_invoice_status/static/src/invoice_dashboard.xml",
        ],
    },
}
