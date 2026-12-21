"""Tests contra Postgres de verdad (la base `finora_test` del Docker local; nunca `finora`).

Se saltan solos si Postgres no está levantado (`make up`).
"""

import asyncio
import datetime as dt
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from finora import repository
from finora.bot.handlers import _to_transactions
from finora.db.models import Base, Category, PaymentMethod, Transaction
from finora.importers.notion import import_into_db
from finora.parsing import Draft

ADMIN_URL = "postgresql://finora:finora@localhost:5434/finora"
TEST_URL = "postgresql+psycopg://finora:finora@localhost:5434/finora_test"
USER = 111

CSV = """﻿Expense,Amount,Billing cycle,Category,Currency,Date,Method of payment
Lidl,-14.60,,Food & Drinks (https://app.notion.com/p/x),EUR,"September 12, 2026",N26
BNP → N26,-10.00,,Abono -> Tarjeta (https://app.notion.com/p/y),EUR,"November 12, 2026",BNP Paribas
BNP→ N26,10.00,,Abono -> Tarjeta (https://app.notion.com/p/y),EUR,"November 11, 2026",N26
Google One,-2.20,August and September,Subscription (https://app.notion.com/p/z),USD,"August 25, 2026",Credit Card
"""


@pytest.fixture(scope="module", autouse=True)
def database():
    try:
        with psycopg.connect(ADMIN_URL, autocommit=True, connect_timeout=2) as conn:
            if not conn.execute("SELECT 1 FROM pg_database WHERE datname = 'finora_test'").fetchone():
                conn.execute("CREATE DATABASE finora_test")
    except psycopg.OperationalError:
        pytest.skip("Postgres local no disponible (make up)")


def run(coro_fn):
    """Crea un esquema limpio y ejecuta `coro_fn(session_factory)`."""

    async def go():
        engine = create_async_engine(TEST_URL)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
        try:
            return await coro_fn(async_sessionmaker(engine, expire_on_commit=False))
        finally:
            await engine.dispose()

    return asyncio.run(go())


def test_import_notion(tmp_path: Path):
    csv_path = tmp_path / "notion.csv"
    csv_path.write_text(CSV, encoding="utf-8")

    async def scenario(factory):
        async with factory() as s, s.begin():
            summary = await import_into_db(s, USER, csv_path)
        async with factory() as s:
            txs = {t.description: t for t in await s.scalars(select(Transaction))}
            visa = await s.scalar(select(PaymentMethod).where(PaymentMethod.name == "BCP Crédito"))
            transfer_cat = await s.scalar(select(Category).where(Category.name == "Abono -> Tarjeta"))
        async with factory() as s, s.begin():
            with pytest.raises(FileExistsError):
                await import_into_db(s, USER, csv_path)
        return summary, txs, visa, transfer_cat

    summary, txs, visa, transfer_cat = run(scenario)
    assert summary["movimientos"] == 4
    assert summary["transferencias emparejadas"] == 1
    assert txs["BNP → N26"].transfer_id == txs["BNP→ N26"].transfer_id is not None
    assert txs["Lidl"].transfer_id is None
    assert transfer_cat.is_transfer
    # "Credit Card" se renombra y su ciclo se calcula: compra del 25/08/2026 → cierre 10/09/2026.
    assert (visa.default_currency, visa.statement_day) == ("USD", 10)
    assert txs["Google One"].statement_date == dt.date(2026, 9, 10)


def test_save_transfer_and_undo():
    draft = Draft(
        description="BNP Paribas → N26",
        amount=Decimal("10.00"),
        currency="EUR",
        date=dt.date(2026, 12, 21),
        kind="transfer",
        payment_method="BNP Paribas",
        to_payment_method="N26",
    )

    async def scenario(factory):
        async with factory() as s, s.begin():
            await repository.ensure_user(s, USER)
            for name in ("BNP Paribas", "N26"):
                await repository.get_or_create_payment_method(s, USER, name, "EUR")
            cat = await repository.get_or_create_category(s, USER, "Abono -> Tarjeta", True)
            methods = {m.name: m for m in await repository.payment_methods(s, USER)}
            s.add_all(_to_transactions(draft, USER, cat.id, methods))
        async with factory() as s:
            legs = list(await s.scalars(select(Transaction).order_by(Transaction.amount)))
        async with factory() as s, s.begin():
            deleted = await repository.delete_last(s, USER)
        async with factory() as s:
            left = await s.scalar(select(func.count()).select_from(Transaction))
        return legs, deleted, left

    legs, deleted, left = run(scenario)
    assert [leg.amount for leg in legs] == [Decimal("-10.00"), Decimal("10.00")]
    assert legs[0].transfer_id == legs[1].transfer_id
    assert len(deleted) == 2 and left == 0  # /deshacer borra las dos patas


def test_new_user_gets_defaults():
    async def scenario(factory):
        async with factory() as s, s.begin():
            await repository.ensure_user(s, USER)
            await repository.ensure_user(s, USER)  # idempotente
        async with factory() as s:
            return await repository.categories(s, USER), await repository.payment_methods(s, USER)

    cats, methods = run(scenario)
    assert len(cats) == len(repository.DEFAULT_CATEGORIES)
    assert [m.name for m in methods] == ["Efectivo"]
