"""Order attribution decisions shared by quotation, SO and draft invoice entry points.

The caller must resolve company, access, roles, current customer ownership and
invoice evidence from authoritative Odoo records inside its write transaction.
"""

from dataclasses import dataclass
from enum import Enum


@dataclass(frozen=True)
class InvoiceEvidence:
    state: str
    ever_posted: bool = False

    @property
    def locks_creator(self) -> bool:
        if self.state == "draft":
            return False
        if self.state == "cancel":
            return self.ever_posted
        # Posted and unrecognized states both require an explicit draft reset.
        return True


class CreatorAccess(Enum):
    DENIED = "denied"
    POSTED_LOCK = "posted_lock"
    NATIVE_WRITE = "native_write"
    CUSTOMER_OWNER_FIELD_ONLY = "customer_owner_field_only"


def creator_access(
    *,
    actor_id: int,
    actor_is_internal: bool,
    actor_has_company_access: bool,
    can_use_order_entry: bool,
    has_native_order_write: bool,
    customer_owner_id: int | None,
    target_is_eligible: bool,
    linked_invoices: tuple[InvoiceEvidence, ...],
) -> CreatorAccess:
    """Authorize a single Creator edit, given verified access and source facts."""
    if not (
        actor_is_internal
        and actor_has_company_access
        and can_use_order_entry
        and target_is_eligible
    ):
        return CreatorAccess.DENIED
    is_customer_owner = actor_id == customer_owner_id
    if not (has_native_order_write or is_customer_owner):
        return CreatorAccess.DENIED
    if any(invoice.locks_creator for invoice in linked_invoices):
        return CreatorAccess.POSTED_LOCK
    if has_native_order_write:
        return CreatorAccess.NATIVE_WRITE
    return CreatorAccess.CUSTOMER_OWNER_FIELD_ONLY


def may_change_customer_owner(
    *,
    is_administrator: bool,
    is_customer_master: bool,
    has_native_record_write: bool,
    has_company_access: bool,
) -> bool:
    """Keep customer-master and document-owner writes inside verified native scope."""
    return (
        has_native_record_write
        and has_company_access
        and (is_administrator or is_customer_master)
    )


def draft_invoice_source(
    *,
    state: str,
    can_use_invoice_entry: bool,
    has_company_access: bool,
    attribution_is_complete: bool,
    order_ids: tuple[int, ...],
) -> int | None:
    """Identify the single verified source before applying creator_access there."""
    if not (
        state == "draft"
        and can_use_invoice_entry
        and has_company_access
        and attribution_is_complete
    ):
        return None
    unique_ids = set(order_ids)
    if len(unique_ids) != 1:
        return None
    order_id = next(iter(unique_ids))
    return order_id if order_id > 0 else None
