{
    'name': 'iWellness COD Dispatch Control — R17 Sales Arrangement isolated candidate',
    'author': 'iWellness',
    'version': '20.0.0.3.0',
    'license': 'LGPL-3',
    'depends': ['iw_so_invoice_status'],
    'data': ['views/cod_arrangement.xml'],
    'auto_install': False,
    'installable': True,
    'pre_init_hook': 'guard_isolated_inactive',
    'post_init_hook': 'guard_isolated_inactive',
}
