"""Reads the CSV that Notion exports from my "Expenses" database.

Columns in the export: Expense, Amount, Billing cycle, Category, Currency, Date, Method of payment.
Notion quirks to clean up:
- Category includes the page's link: "Food & Drinks (https://app.notion.com/p/...)".
- Date comes as text: "September 20, 2026".
- The CSV starts with a BOM (utf-8-sig).
- Some names are changed to be clear in Finora: the "Credit Card" is the BCP one, and two categories
  were in Spanish.

Usage: `make import-notion` (reads, pairs transfers and saves to Postgres).
"""

import csv
import hashlib
import re
import uuid
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

PAYMENT_METHOD_RENAMES = {"Credit Card": "BCP Credit"}
CATEGORY_RENAMES = {"Abono": "Income", "Abono -> Tarjeta": "Own transfer"}
_NOTION_LINK = re.compile(r"\s*\(https?://[^)]*\)\s*$")


@dataclass(frozen=True)
class NotionExpense:
    description: str
    amount: Decimal  # signed: negative = spending, positive = income or credit
    currency: str
    date: date
    category: str
    payment_method: str | None
    billing_cycle_raw: str | None  # free text from Notion; Finora calculates it again


def parse_row(row: dict[str, str]) -> NotionExpense:
    method = row["Method of payment"].strip() or None
    category = _NOTION_LINK.sub("", row["Category"]).strip()
    return NotionExpense(
        description=row["Expense"].strip(),
        # Decimal, never float: 0.1 + 0.2 != 0.3 in float, and with money that is not acceptable.
        amount=Decimal(row["Amount"].strip()),
        currency=row["Currency"].strip().upper(),
        date=datetime.strptime(row["Date"].strip(), "%B %d, %Y").date(),
        category=CATEGORY_RENAMES.get(category, category),
        payment_method=PAYMENT_METHOD_RENAMES.get(method, method) if method else None,
        billing_cycle_raw=row["Billing cycle"].strip() or None,
    )


def parse_rows(rows: Iterable[dict[str, str]]) -> list[NotionExpense]:
    return [parse_row(r) for r in rows]


def read_csv(path: Path) -> list[NotionExpense]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return parse_rows(csv.DictReader(f))


# ── Pairing transfers ────────────────────────────────────────────────────────────────────

TRANSFER_CATEGORIES = {"Own transfer", "Credit card payments"}
CREDIT_CARD_CLOSING_DAY = {"BCP Credit": 10}  # checked against the official schedules


def pair_transfers(rows: list[NotionExpense], max_days: int = 3) -> dict[int, uuid.UUID]:
    """Joins the two legs of each transfer: returns {row index: transfer_id}.

    Two rows are the same transfer if both have a transfer category, opposite amounts (-10 and +10),
    the same currency, different payment methods and at most `max_days` days between them. Rows without
    a partner are left without a transfer_id: the other leg is never made up.
    """
    legs = [i for i, r in enumerate(rows) if r.category in TRANSFER_CATEGORIES]
    paired: dict[int, uuid.UUID] = {}
    for pos, i in enumerate(legs):
        if i in paired:
            continue
        a = rows[i]
        for j in legs[pos + 1 :]:
            b = rows[j]
            if (
                j not in paired
                and a.amount == -b.amount
                and a.currency == b.currency
                and a.payment_method != b.payment_method
                and abs((a.date - b.date).days) <= max_days
            ):
                paired[i] = paired[j] = uuid.uuid4()
                break
    return paired


# ── Importing into Postgres ──────────────────────────────────────────────────────────────


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def import_into_db(session: "AsyncSession", user_id: int, path: Path) -> dict[str, int]:
    """Saves the Notion CSV as the user's transactions. Returns a short summary.

    - Creates the categories and payment methods that appear in the CSV and don't exist yet.
      The default currency of each payment method is the one I used most with it.
    - Notion's billing cycle (free text) is dropped and calculated again with finora.billing.
    - Uses the file's hash: if I already imported this very CSV, it isn't imported again.
    """
    from finora import repository
    from finora.billing import statement_date
    from finora.db.models import Transaction

    digest = file_sha256(path)
    if await repository.file_already_imported(session, user_id, digest):
        raise FileExistsError("This CSV was already imported (same hash).")

    rows = read_csv(path)
    await repository.ensure_user(session, user_id)

    categories = {
        name: await repository.get_or_create_category(session, user_id, name, name in TRANSFER_CATEGORIES)
        for name in sorted({r.category for r in rows})
    }
    currency_by_method: dict[str, Counter] = {}
    for r in rows:
        if r.payment_method:
            currency_by_method.setdefault(r.payment_method, Counter())[r.currency] += 1
    methods = {
        name: await repository.get_or_create_payment_method(
            session, user_id, name, counts.most_common(1)[0][0], CREDIT_CARD_CLOSING_DAY.get(name)
        )
        for name, counts in currency_by_method.items()
    }

    transfer_ids = pair_transfers(rows)
    for i, r in enumerate(rows):
        method = methods.get(r.payment_method) if r.payment_method else None
        closing_day = method.statement_day if method else None
        session.add(
            Transaction(
                user_id=user_id,
                description=r.description,
                amount=r.amount,
                currency=r.currency,
                date=r.date,
                category_id=categories[r.category].id,
                payment_method_id=method.id if method else None,
                statement_date=statement_date(r.date, closing_day) if closing_day else None,
                transfer_id=transfer_ids.get(i),
                source="notion",
                file_hash=digest,
            )
        )
    await session.flush()
    return {
        "transactions": len(rows),
        "categories": len(categories),
        "payment methods": len(methods),
        "paired transfers": len(transfer_ids) // 2,
    }


async def _main(user_id: int, path: Path) -> None:
    from finora.db.session import async_session_factory

    async with async_session_factory()() as session, session.begin():
        summary = await import_into_db(session, user_id, path)
    for key, value in summary.items():
        print(f"  {key}: {value}")


if __name__ == "__main__":
    import argparse
    import asyncio

    from finora.config import get_settings

    parser = argparse.ArgumentParser(description="Imports the Notion CSV into Postgres.")
    parser.add_argument("--file", type=Path, default=Path("data/private/notion_expenses.csv"))
    parser.add_argument("--user", type=int, help="Telegram id (by default, the only one in ALLOWED_USER_IDS)")
    args = parser.parse_args()
    allowed = get_settings().allowed_ids
    user = args.user or (next(iter(allowed)) if len(allowed) == 1 else None)
    if user is None:
        parser.error("pass --user <Telegram id> or set a single id in ALLOWED_USER_IDS")
    print(f"Importing {args.file} for user {user}…")
    asyncio.run(_main(user, args.file))
