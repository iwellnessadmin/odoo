# Controlled Staging candidate; feature remains disabled by default. Runtime UAT pending.
{
    "name": "iWellness Sales Channel Eligibility — Staging adapter",
    "version": "20.0.0.1.0",
    "summary": "Reuse existing Studio channel and product membership; controlled Staging UAT",
    "author": "iWellness",
    "license": "LGPL-3",
    "depends": ["sale", "sale_loyalty"],
    "data": ["views/channel_views.xml"],
    "assets": {
        "web.assets_backend": [
            "iw_sales_channel_eligibility/static/src/js/channel_picker.js",
        ],
    },
    "installable": True,
    "application": False,
    "auto_install": False,
}
