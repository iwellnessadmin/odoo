{
    'name': 'iWellness Channel Dashboard Detail',
    'version': '20.0.0.3.0',
    'license': 'LGPL-3',
    'author': 'iWellness',
    'depends': ['iw_ds_dashboard'],
    'data': ['views/revenue_detail.xml'],
    'assets': {
        'spreadsheet.o_spreadsheet': [
            'iw_cfg_c37_dashboard_drilldown/static/src/dashboard_detail.js',
            'iw_cfg_c37_dashboard_drilldown/static/src/dashboard_detail.xml',
        ],
    },
    'installable': True,
    'application': False,
}
