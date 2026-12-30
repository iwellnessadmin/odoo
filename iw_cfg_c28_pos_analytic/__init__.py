from . import models
def pre_init_hook(env):
    env.cr.execute("SELECT count(*) FROM ir_model_fields WHERE model='x_sales_channel' AND name='x_name' AND ttype='char'")
    if env.cr.fetchone()[0]!=1:
        raise RuntimeError('Approved Sales Channel Studio provider must be deployed first')
