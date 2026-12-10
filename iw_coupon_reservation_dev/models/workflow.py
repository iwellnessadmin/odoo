from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from .reservation_store import ReservationStore


@dataclass
class CouponOperation:
    cursor: object
    phase: str
    order_id: int
    card_id: int
    used: float
    history_values: dict | None = None
    remaining_points: float | None = None
    invoice_id: int | None = None
    captured: list = field(default_factory=list)


_coupon_operation = ContextVar("iw_coupon_operation", default=None)


@contextmanager
def coupon_operation(operation):
    token = _coupon_operation.set(operation)
    try:
        yield
    finally:
        _coupon_operation.reset(token)


def current_operation(cursor):
    active = _coupon_operation.get()
    return active if active and active.cursor is cursor else None


def lock_sale_orders(env, orders):
    store = ReservationStore(env.cr)
    orders.flush_recordset(["state"])
    store.lock_orders(orders.ids)
    orders.invalidate_recordset(["state", "order_line", "coupon_point_ids", "applied_coupon_ids"], flush=False)
    return store
