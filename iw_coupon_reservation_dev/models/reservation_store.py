"""PostgreSQL persistence for the private Direct Sales reservation workflow.

The Odoo adapter owns authorization, flush/invalidation, native business
effects and the outer transaction. A database serialization error or deadlock
must reach the outer retry boundary.
"""

from dataclasses import dataclass
from datetime import date


class ReservationConflict(Exception):
    """The reservation no longer permits the requested transition."""


@dataclass(frozen=True)
class Reservation:
    id: int
    order_id: int
    card_id: int
    company_id: int
    partner_id: int
    program_revision_id: int
    expiry_date: date
    state: str
    invoice_id: int | None
    history_id: int | None


COLUMNS = (
    "id, order_id, card_id, company_id, partner_id, program_revision_id, expiry_date, "
    "state, invoice_id, history_id"
)
CURRENT_ORDER_STATES = "state IN ('reserved', 'redeemed')"

INDEXES = (
    """
        CREATE UNIQUE INDEX IF NOT EXISTS iw_coupon_reservation_active_card_uniq
        ON iw_coupon_reservation (card_id) WHERE state = 'reserved'
    """,
    """
        CREATE UNIQUE INDEX IF NOT EXISTS iw_coupon_reservation_current_order_uniq
        ON iw_coupon_reservation (order_id) WHERE state IN ('reserved', 'redeemed')
    """,
    """
        CREATE UNIQUE INDEX IF NOT EXISTS iw_coupon_reservation_invoice_uniq
        ON iw_coupon_reservation (invoice_id) WHERE invoice_id IS NOT NULL
    """,
    """
        CREATE UNIQUE INDEX IF NOT EXISTS iw_coupon_reservation_history_uniq
        ON iw_coupon_reservation (history_id) WHERE history_id IS NOT NULL
    """,
)


def install_indexes(cursor):
    for statement in INDEXES:
        cursor.execute(statement)


class ReservationStore:
    def __init__(self, cursor):
        self.cursor = cursor

    def lock_orders(self, order_ids):
        self._lock_rows(
            order_ids, "SELECT id FROM sale_order WHERE id IN %s ORDER BY id FOR UPDATE"
        )

    def lock_cards(self, card_ids):
        self._lock_rows(
            card_ids, "SELECT id FROM loyalty_card WHERE id IN %s ORDER BY id FOR UPDATE"
        )

    def _lock_rows(self, ids, statement):
        expected = sorted(set(ids))
        if not expected:
            return
        self.cursor.execute(statement, (tuple(expected),))
        if [row[0] for row in self.cursor.fetchall()] != expected:
            raise ReservationConflict("A reservation source record is no longer available.")

    def get_for_orders(self, order_ids, *, lock=False, include_released=False):
        order_ids = tuple(sorted(set(order_ids)))
        if not order_ids:
            return []
        statement = f"SELECT {COLUMNS} FROM iw_coupon_reservation WHERE order_id IN %s"
        if not include_released:
            statement += f" AND {CURRENT_ORDER_STATES}"
        statement += " ORDER BY id"
        if lock:
            statement += " FOR UPDATE"
        self.cursor.execute(statement, (order_ids,))
        return [Reservation(*row) for row in self.cursor.fetchall()]

    def _get_by_id(self, reservation_id):
        self.cursor.execute(
            f"SELECT {COLUMNS} FROM iw_coupon_reservation WHERE id = %s FOR UPDATE",
            (reservation_id,),
        )
        row = self.cursor.fetchone()
        if row is None:
            raise ReservationConflict("The reservation is no longer available.")
        return Reservation(*row)

    def reserve(
        self, *, order_id, card_id, company_id, partner_id, program_revision_id,
        expiry_date, actor_id,
    ):
        """Reserve a selected coupon after the caller locks its source order and card."""
        with_source = (order_id, card_id, company_id, partner_id, program_revision_id, expiry_date)
        self.cursor.execute(
            f"""
                INSERT INTO iw_coupon_reservation (
                    order_id, card_id, company_id, partner_id, program_revision_id, expiry_date,
                    state, create_uid, write_uid, create_date, write_date
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, 'reserved', %s, %s,
                    timezone('UTC', now()), timezone('UTC', now())
                ) ON CONFLICT DO NOTHING
                RETURNING {COLUMNS}
            """,
            (*with_source, actor_id, actor_id),
        )
        row = self.cursor.fetchone()
        if row is not None:
            return Reservation(*row)

        records = self.get_for_orders((order_id,), lock=True)
        if records:
            existing = records[0]
            existing_source = (
                existing.order_id, existing.card_id, existing.company_id, existing.partner_id,
                existing.program_revision_id, existing.expiry_date,
            )
            if existing.state == "reserved" and existing_source == with_source:
                return existing

        raise ReservationConflict("The order or coupon already has a conflicting reservation.")

    def redeem(self, reservation_id, *, invoice_id, history_id, actor_id):
        """Settle after native Invoice Post, stock and History complete in this transaction."""
        existing = self._get_by_id(reservation_id)
        if existing.state == "redeemed":
            if existing.invoice_id == invoice_id and existing.history_id == history_id:
                return existing
            raise ReservationConflict("The reservation has already settled through another event.")
        if existing.state != "reserved":
            raise ReservationConflict("Only an active reservation can be settled.")

        self.cursor.execute(
            f"""
                UPDATE iw_coupon_reservation
                SET state = 'redeemed', invoice_id = %s, history_id = %s,
                    write_uid = %s, write_date = timezone('UTC', now())
                WHERE id = %s
                RETURNING {COLUMNS}
            """,
            (invoice_id, history_id, actor_id, reservation_id),
        )
        return Reservation(*self.cursor.fetchone())

    def release(self, reservation_id, *, actor_id):
        """Release after the caller verifies that native order cancellation completed."""
        existing = self._get_by_id(reservation_id)
        if existing.state == "released":
            return existing
        if existing.state != "reserved":
            raise ReservationConflict("The settled coupon requires a governed refund workflow.")

        self.cursor.execute(
            f"""
                UPDATE iw_coupon_reservation
                SET state = 'released', write_uid = %s, write_date = timezone('UTC', now())
                WHERE id = %s
                RETURNING {COLUMNS}
            """,
            (actor_id, reservation_id),
        )
        return Reservation(*self.cursor.fetchone())
