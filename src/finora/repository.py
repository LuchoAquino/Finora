"""Todas las lecturas y escrituras a Postgres pasan por aquí.

Así el bot y los importadores no escriben SQL: piden "dame los medios de pago de este usuario"
o "guarda estos movimientos". Si mañana cambia el esquema, solo se toca este archivo.
"""

import datetime as dt
from decimal import Decimal

from sqlalchemy import delete, extract, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finora.db.models import Category, PaymentMethod, Transaction, User

# Categorías con las que empieza un usuario nuevo (las de mi Notion, menos las muy personales).
# Las marcadas True son movimientos entre cuentas propias: no cuentan como gasto.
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
    "Abono": False,  # ingresos: sueldo, depósitos, devoluciones…
    "Abono -> Tarjeta": True,
    "Credit card payments": True,
}
DEFAULT_PAYMENT_METHODS = {"Efectivo": "EUR"}


async def ensure_user(session: AsyncSession, user_id: int) -> User:
    """Devuelve el usuario y, si es nuevo, lo crea con las categorías y medios de pago iniciales."""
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


async def category_history(session: AsyncSession, user_id: int) -> list[tuple[str, int]]:
    """(descripción, category_id) de todos mis movimientos: la materia prima de la ⭐."""
    rows = await session.execute(
        select(Transaction.description, Transaction.category_id).where(Transaction.user_id == user_id)
    )
    return [(d, c) for d, c in rows]


async def file_already_imported(session: AsyncSession, user_id: int, file_hash: str) -> bool:
    found = await session.scalar(
        select(Transaction.id).where(Transaction.user_id == user_id, Transaction.file_hash == file_hash).limit(1)
    )
    return found is not None


async def delete_last(session: AsyncSession, user_id: int) -> list[Transaction]:
    """Borra el último movimiento que registré con el bot (y su otra pata si es transferencia).

    No toca lo importado de Notion: `/deshacer` es para corregir lo último que mandé.
    """
    last = await session.scalar(
        select(Transaction)
        .where(Transaction.user_id == user_id, Transaction.source != "notion")
        .order_by(Transaction.created_at.desc())
        .limit(1)
    )
    if last is None:
        return []
    same = Transaction.transfer_id == last.transfer_id if last.transfer_id else Transaction.id == last.id
    victims = list(await session.scalars(select(Transaction).where(Transaction.user_id == user_id, same)))
    await session.execute(delete(Transaction).where(Transaction.id.in_([t.id for t in victims])))
    return victims


async def month_summary(
    session: AsyncSession, user_id: int, year: int, month: int
) -> list[tuple[str, str, Decimal, bool]]:
    """(categoría, moneda, total, es_transferencia) del mes, ordenado de mayor a menor gasto."""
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


def today(tz: str) -> dt.date:
    from zoneinfo import ZoneInfo

    return dt.datetime.now(ZoneInfo(tz)).date()
