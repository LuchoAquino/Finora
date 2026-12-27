"""Every read and write to Postgres goes through here.

That way the bot and the importers write no SQL: they ask "give me this user's payment methods" or
"save these transactions". If the schema changes tomorrow, only this file is touched.
"""

import datetime as dt
from decimal import Decimal

from sqlalchemy import delete, extract, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finora import duplicates
from finora.db.models import Category, PaymentMethod, Transaction, User

# Categories a new user starts with (the ones from my Notion, minus the very personal ones).
# Those marked True are movements between one's own accounts: they don't count as spending.
DEFAULT_CATEGORIES: dict[str, bool] = {
    "Food & Drinks": False,
    "Groceries": False,
    "Transport": False,
    "Housing": False,
    "Subscription": False,
    "Entertainment": False,
    "Clothes": False,
    "Health Insurance": False,
    "Other": False,
    "Income": False,  # salary, deposits, refunds…
    "Bank fees": False,  # taxes, commissions, maintenance: real spending, so that the accounts add up
    "Own transfer": True,
    "Credit card payments": True,
}
DEFAULT_PAYMENT_METHODS = {"Cash": "EUR"}


async def ensure_user(session: AsyncSession, user_id: int) -> User:
    """Returns the user and, if new, creates them with the initial categories and payment methods."""
    user = await session.get(User, user_id)
    if user is None:
        user = User(id=user_id)
        session.add(user)
        session.add_all(Category(user_id=user_id, name=n, is_transfer=t) for n, t in DEFAULT_CATEGORIES.items())
        session.add_all(
            PaymentMethod(user_id=user_id, name=n, default_currency=c) for n, c in DEFAULT_PAYMENT_METHODS.items()
        )
        await session.flush()
    return user


async def payment_methods(session: AsyncSession, user_id: int) -> list[PaymentMethod]:
    query = select(PaymentMethod).where(PaymentMethod.user_id == user_id).order_by(PaymentMethod.id)
    rows = await session.scalars(query)
    return list(rows)


async def categories(session: AsyncSession, user_id: int) -> list[Category]:
    rows = await session.scalars(select(Category).where(Category.user_id == user_id).order_by(Category.id))
    return list(rows)


async def get_or_create_category(session: AsyncSession, user_id: int, name: str, is_transfer: bool = False) -> Category:
    cat = await session.scalar(select(Category).where(Category.user_id == user_id, Category.name == name))
    if cat is None:
        cat = Category(user_id=user_id, name=name, is_transfer=is_transfer)
        session.add(cat)
        await session.flush()
    return cat


async def get_or_create_payment_method(
    session: AsyncSession, user_id: int, name: str, default_currency: str, statement_day: int | None = None
) -> PaymentMethod:
    pm = await session.scalar(select(PaymentMethod).where(PaymentMethod.user_id == user_id, PaymentMethod.name == name))
    if pm is None:
        pm = PaymentMethod(user_id=user_id, name=name, default_currency=default_currency, statement_day=statement_day)
        session.add(pm)
        await session.flush()
    return pm


async def save_payment_method(
    session: AsyncSession, user_id: int, name: str, default_currency: str, card_last4: str | None = None
) -> PaymentMethod:
    """/method: creates the payment method or updates its currency and, if given, the card's last 4 digits."""
    pm = await get_or_create_payment_method(session, user_id, name, default_currency)
    pm.default_currency = default_currency
    if card_last4:
        pm.card_last4 = card_last4
    return pm


async def category_history(session: AsyncSession, user_id: int) -> list[tuple[str, int]]:
    """(description, category_id) of all my transactions: the raw material of the ⭐."""
    rows = await session.execute(
        select(Transaction.description, Transaction.category_id).where(Transaction.user_id == user_id)
    )
    return [(d, c) for d, c in rows]


async def file_already_imported(session: AsyncSession, user_id: int, file_hash: str) -> bool:
    found = await session.scalar(
        select(Transaction.id).where(Transaction.user_id == user_id, Transaction.file_hash == file_hash).limit(1)
    )
    return found is not None


async def file_import_info(session: AsyncSession, user_id: int, file_hash: str) -> tuple[int, dt.datetime] | None:
    """If I already saved transactions from this file (photo or PDF): how many and when. If not, None."""
    row = (
        await session.execute(
            select(func.count(Transaction.id), func.min(Transaction.created_at)).where(
                Transaction.user_id == user_id, Transaction.file_hash == file_hash
            )
        )
    ).one()
    return (row[0], row[1]) if row[0] else None


async def transactions_between(session: AsyncSession, user_id: int, start: dt.date, end: dt.date) -> list[Transaction]:
    """My transactions between two dates (both included): the base for finding duplicates."""
    query = select(Transaction).where(Transaction.user_id == user_id, Transaction.date.between(start, end))
    return list(await session.scalars(query))


async def find_duplicate(
    session: AsyncSession, user_id: int, date: dt.date, amount: Decimal, currency: str, method_id: int | None
) -> Transaction | None:
    """The saved transaction that looks like this same one (rule in duplicates.py), or None."""
    margin = dt.timedelta(days=duplicates.MAX_DAYS)
    existing = await transactions_between(session, user_id, date - margin, date + margin)
    candidate = duplicates.Candidate(date, amount, currency, method_id)
    return duplicates.match([candidate], existing)[0] or duplicates.match_other_currency(candidate, existing)


async def delete_last(session: AsyncSession, user_id: int) -> list[Transaction]:
    """Deletes the last thing I saved with the bot: a transaction, a transfer (its 2 legs) or a whole
    batch from a PDF.

    Everything saved together shares its `created_at` (Postgres gives the same now() to the whole
    database transaction), so "the last thing" = all the rows with the most recent created_at.
    It doesn't touch what was imported from Notion: `/undo` is for correcting the last thing I sent.
    """
    last = await session.scalar(
        select(Transaction)
        .where(Transaction.user_id == user_id, Transaction.source != "notion")
        .order_by(Transaction.created_at.desc())
        .limit(1)
    )
    if last is None:
        return []
    same = Transaction.created_at == last.created_at
    victims = list(await session.scalars(select(Transaction).where(Transaction.user_id == user_id, same)))
    await session.execute(delete(Transaction).where(Transaction.id.in_([t.id for t in victims])))
    return victims


async def month_summary(
    session: AsyncSession, user_id: int, year: int, month: int
) -> list[tuple[str, str, Decimal, bool]]:
    """(category, currency, total, is_transfer) of the month, from the most spent to the least."""
    total = func.sum(Transaction.amount)
    rows = await session.execute(
        select(Category.name, Transaction.currency, total, Category.is_transfer)
        .join(Category, Transaction.category_id == Category.id)
        .where(
            Transaction.user_id == user_id,
            extract("year", Transaction.date) == year,
            extract("month", Transaction.date) == month,
        )
        .group_by(Category.name, Transaction.currency, Category.is_transfer)
        .order_by(total)
    )
    return [(name, cur, amount, is_transfer) for name, cur, amount, is_transfer in rows]


async def sheet_rows(session: AsyncSession, user_id: int) -> list[list]:
    """All my transactions as rows of the Transactions tab, from the newest to the oldest."""
    from finora.sheets import to_row

    rows = await session.execute(
        select(
            Transaction.description,
            Transaction.amount,
            Category.name,
            Transaction.date,
            Transaction.currency,
            PaymentMethod.name,
            Transaction.statement_date,
            Transaction.id,
        )
        .join(Category, Transaction.category_id == Category.id)
        .outerjoin(PaymentMethod, Transaction.payment_method_id == PaymentMethod.id)
        .where(Transaction.user_id == user_id)
        .order_by(Transaction.date.desc(), Transaction.created_at.desc())
    )
    return [to_row(*r) for r in rows]


async def transfer_category_names(session: AsyncSession, user_id: int) -> list[str]:
    return [c.name for c in await categories(session, user_id) if c.is_transfer]


async def set_sheet(session: AsyncSession, user_id: int, sheet_id: str | None) -> None:
    user = await ensure_user(session, user_id)
    user.sheet_id = sheet_id


async def get_sheet(session: AsyncSession, user_id: int) -> str | None:
    user = await session.get(User, user_id)
    return user.sheet_id if user else None


def today(tz: str) -> dt.date:
    from zoneinfo import ZoneInfo

    return dt.datetime.now(ZoneInfo(tz)).date()
