"""Pure calculations: signed company-currency amounts, no Odoo privileges."""
from calendar import monthrange
from decimal import Decimal


def working_days(month, as_of, exceptions):
    dates = [month.replace(day=d) for d in range(1, monthrange(month.year, month.month)[1] + 1)]
    dates = [d for d in dates if exceptions.get(d, d.weekday() < 5)]
    elapsed = sum(d <= as_of for d in dates)
    total = len(dates)
    return total, elapsed, Decimal(elapsed) / Decimal(total) if total else None


def achievement(sales, target, time_pass):
    sales, target = Decimal(str(sales)), Decimal(str(target or 0))
    if target <= 0:
        return None, None, "unset"
    achieved = sales / target
    if time_pass is None or time_pass <= 0:
        return achieved, None, "no_calendar"
    pace = achieved / time_pass
    status = "green" if pace >= 1 else "yellow" if pace >= Decimal("0.85") else "orange"
    return achieved, pace, status


def aggregate(members, viewer_id, facts):
    """Facts have already passed company/channel/date and attribution checks."""
    owners = {uid: Decimal(0) for uid in members}
    own = Decimal(0)
    created = Decimal(0)
    for owner_id, creator_id, amount in facts:
        amount = Decimal(str(amount))
        if owner_id in owners:
            owners[owner_id] += amount
        if owner_id == viewer_id:
            own += amount
        if creator_id == viewer_id:
            created += amount
    ordered = sorted(owners, key=lambda uid: (-owners[uid], uid))
    ranks = []
    last_amount = None
    rank = 0
    for position, uid in enumerate(ordered, 1):
        if owners[uid] != last_amount:
            rank = position
        ranks.append((rank, uid, owners[uid]))
        last_amount = owners[uid]
    return own, created, sum(owners.values(), Decimal(0)), ranks
