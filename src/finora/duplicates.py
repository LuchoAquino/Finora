"""Did I already log this transaction? (docs/plan.md §4)

Rule: **same amount (signed) and currency, date within ±3 days, and same payment method or one of the
two empty.** The ±3 is there because the bank records a payment 1-3 days after the receipt.

Nothing is ever merged or discarded automatically: this only finds candidates and the bot ASKS.

One-to-one matching: a saved transaction can be "the duplicate" of only one new transaction. So if
the PDF has two identical charges of 2.00 € on the same day and I logged only one, the second comes
out as new (instead of both being duplicates of the same one).
"""

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal
from itertools import combinations
from typing import Protocol

MAX_DAYS = 3


@dataclass
class Candidate:
    date: dt.date
    amount: Decimal  # signed
    currency: str
    method_id: int | None


class Existing(Protocol):  # a row of `transactions` (or anything with these fields)
    id: object
    date: dt.date
    amount: Decimal
    currency: str
    payment_method_id: int | None


def _same(c: Candidate, t: Existing, max_days: int) -> bool:
    return (
        t.amount == c.amount
        and t.currency == c.currency
        and abs((t.date - c.date).days) <= max_days
        and (t.payment_method_id is None or c.method_id is None or t.payment_method_id == c.method_id)
    )


def match(candidates: list[Candidate], existing: list[Existing]) -> list[Existing | None]:
    """For each candidate, the saved transaction that looks like the same one (or None).

    Same-day ones are matched first and those within ±1-3 days later, so that an exact match isn't
    lost because an approximate one "took" the transaction.
    """
    result: list[Existing | None] = [None] * len(candidates)
    used: set = set()
    for window in (0, MAX_DAYS):
        for i, c in enumerate(candidates):
            if result[i] is not None:
                continue
            options = [t for t in existing if t.id not in used and _same(c, t, window)]
            if options:
                best = min(options, key=lambda t: abs((t.date - c.date).days))
                result[i] = best
                used.add(best.id)
    return result


def match_other_currency(c: Candidate, existing: list[Existing]) -> Existing | None:
    """The same payment with a misread currency (12 "soles" and 12 dollars), or None.

    Two screenshots can show the same row and the AI may read "$" as soles in one of them. The rule is
    stricter than the usual one: exact amount, same day and the same payment method, known in both.
    It isn't used for PDFs: there the bank states the currency, so two currencies are two payments.
    """
    for t in existing:
        same_method = c.method_id is not None and t.payment_method_id == c.method_id
        if t.amount == c.amount and t.date == c.date and same_method and t.currency != c.currency:
            return t
    return None


# ── Groups: several bank charges = a single entry of mine ───────────────────────────────
#
# When I logged by hand, I sometimes added up several charges and logged them as one (laundry
# −2 −2 −1 → "Washing −5"). So, after the one-to-one matching, I look for combinations of the
# leftover charges that add up to EXACTLY a leftover entry.
# A sum can match by chance: that is why the bot shows the groups and asks.

GROUP_DAYS = 10  # the charges of a group are at most 10 days before or after the entry
GROUP_MAX_SIZE = 6
GROUP_MAX_POOL = 18  # limit of charges to combine per entry (C(18, 6) ≈ 18 thousand sums: instant)


def _compatible(c: Candidate, t: Existing) -> bool:
    return (
        c.currency == t.currency
        and (c.amount < 0) == (t.amount < 0)
        and abs((c.date - t.date).days) <= GROUP_DAYS
        and (t.payment_method_id is None or c.method_id is None or t.payment_method_id == c.method_id)
    )


def _best_combo(t: Existing, candidates: list[Candidate], taken: set[int]) -> tuple[int, list[int]] | None:
    """The smallest group that adds up to `t` and, among those, the closest in date: (distance, indexes)."""
    distance = {
        i: abs((c.date - t.date).days) for i, c in enumerate(candidates) if i not in taken and _compatible(c, t)
    }
    pool = sorted(distance, key=distance.get)[:GROUP_MAX_POOL]
    for size in range(2, GROUP_MAX_SIZE + 1):
        found = [c for c in combinations(pool, size) if sum(candidates[i].amount for i in c) == t.amount]
        if found:
            best = min(found, key=lambda c: sum(distance[i] for i in c))
            return sum(distance[i] for i in best), sorted(best)
    return None


def find_groups(candidates: list[Candidate], existing: list[Existing]) -> list[tuple[Existing, list[int]]]:
    """(entry, indexes of the candidates that add up to it). Each candidate goes into one group only.

    The group closest in date, among ALL the entries, is chosen first; then the next one. That way an
    entry from 31/12 doesn't take the charges from 01/01 that belonged to the entry from 01/01.
    """
    groups: list[tuple[Existing, list[int]]] = []
    taken: set[int] = set()
    left = list(existing)
    while left:
        options = [(found, t) for t in left if (found := _best_combo(t, candidates, taken))]
        if not options:
            break
        (_, combo), t = min(options, key=lambda o: o[0][0])
        taken.update(combo)
        groups.append((t, combo))
        left.remove(t)
    return sorted(groups, key=lambda g: g[0].date)
