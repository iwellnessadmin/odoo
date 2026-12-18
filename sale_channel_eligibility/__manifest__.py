{
    "name": "Sales Channel Product Eligibility",
    "version": "20.0.0.1.0",
    "summary": "Order-context product eligibility for a clean development pilot",
    "license": "LGPL-3",
    "depends": ["sale"],
    "data": ["security/ir.model.access.csv", "views/channel_views.xml"],
    "assets": {
        "web.assets_backend": [
            "sale_channel_eligibility/static/src/js/channel_picker.js",
        ],
    },
    "installable": True,
    "application": False,
    "auto_install": False,
}
