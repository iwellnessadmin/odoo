"""Provide the Studio-compatible schema before dashboard registry loading.

No business reference records, customer data, transaction records, or policy
flags are imported. Existing complete compatible schemas are preserved.
"""
import logging

from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)
MODELS = (
    ("x_sales_channel_group", "Sales Channel Group"),
    ("x_sales_channel", "Sales Channel"),
)
FIELDS = (
    ("x_sales_channel", "x_channel_group", "many2one", "x_sales_channel_group"),
    ("sale.order", "x_sales_channel_id", "many2one", "x_sales_channel"),
    ("account.move", "x_sales_channel_id", "many2one", "x_sales_channel"),
    ("product.template", "x_studio_allowed_sales_channels_1", "many2many", "x_sales_channel"),
)


def _field(env, model, name):
    return env["ir.model.fields"].search([("model", "=", model), ("name", "=", name)])


def _validate(env):
    for model, _ in MODELS:
        r = env["ir.model"].search([("model", "=", model)])
        n = _field(env, model, "x_name")
        if len(r) != 1 or r.state != "manual" or len(n) != 1 or n.ttype != "char":
            raise UserError("Incompatible existing Sales Channel model: %s" % model)
    for model, name, kind, relation in FIELDS:
        f = _field(env, model, name)
        if len(f) != 1 or f.ttype != kind or f.relation != relation or not f.store:
            raise UserError("Incompatible existing Sales Channel field: %s.%s" % (model, name))


def post_init_hook(env):
    """Existing complete provider: validate only; clean DB: create schema only."""
    im = env["ir.model"]
    found = im.search([("model", "in", [m for m, _ in MODELS])])
    if found:
        _validate(env)
        _logger.info("Sales Channel schema provider: existing compatible schema preserved")
        return
    if any(_field(env, m, n) for m, n, _, _ in FIELDS):
        raise UserError("Partial Sales Channel schema; manual reconciliation required")
    for model, label in MODELS:
        im.create({"name": label, "model": model, "state": "manual"})
    for model, name, kind, relation in FIELDS:
        values = {
            "model_id": im._get(model).id, "name": name,
            "field_description": name, "ttype": kind, "relation": relation,
            "state": "manual", "store": True,
        }
        if kind == "many2one":
            values["on_delete"] = "set null"
        env["ir.model.fields"].create(values)
    # Replace generated ACLs on just-created models only. No existing ACL
    # or user membership is modified on a database with a compatible schema.
    access = env["ir.access"]
    for model, _ in MODELS:
        m = im._get(model)
        access.search([("model_id", "=", m.id)]).unlink()
        access.create({
            "name": "IW Channel schema manager", "model_id": m.id,
            "group_id": env.ref("sales_team.group_sale_manager").id,
            "operation": "cru", "active": True, "domain": False,
        })
    access.create({
        "name": "IW Channel schema sales read",
        "model_id": im._get("x_sales_channel").id,
        "group_id": env.ref("sales_team.group_sale_salesman").id,
        "operation": "r", "active": True, "domain": False,
    })
    _validate(env)
    _logger.info("Sales Channel schema provider: created compatible manual schema; no business seed records")
