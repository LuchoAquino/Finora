"""Lee el CSV que exporta Notion de mi base "Expenses".

Columnas del export: Expense, Amount, Billing cycle, Category, Currency, Date, Method of payment.
Particularidades de Notion que hay que limpiar:
- Category trae el link de la página: "Food & Drinks (https://app.notion.com/p/...)".
- Date viene en inglés: "September 20, 2026".
- El CSV empieza con BOM (utf-8-sig).
- Dos medios de pago se renombran para que sean claros en Finora:
  "Credit Card" (la tarjeta de crédito BCP) → "BCP Crédito" y "Cash" → "Efectivo".

Uso: `make import-notion` (lee, empareja transferencias y guarda en Postgres).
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

PAYMENT_METHOD_RENAMES = {"Credit Card": "BCP Crédito", "Cash": "Efectivo"}
_NOTION_LINK = re.compile(r"\s*\(https?://[^)]*\)\s*$")


@dataclass(frozen=True)
class NotionExpense:
    description: str
    amount: Decimal  # con signo: negativo = gasto, positivo = ingreso o abono
    currency: str
    date: date
    category: str
    payment_method: str | None
    billing_cycle_raw: str | None  # texto libre de Notion; en Finora se recalcula


def parse_row(row: dict[str, str]) -> NotionExpense:
    method = row["Method of payment"].strip() or None
    return NotionExpense(
        description=row["Expense"].strip(),
        # Decimal, nunca float: 0.1 + 0.2 != 0.3 en float, y con dinero eso no se acepta.
        amount=Decimal(row["Amount"].strip()),
        currency=row["Currency"].strip().upper(),
        date=datetime.strptime(row["Date"].strip(), "%B %d, %Y").date(),
        category=_NOTION_LINK.sub("", row["Category"]).strip(),
        payment_method=PAYMENT_METHOD_RENAMES.get(method, method) if method else None,
        billing_cycle_raw=row["Billing cycle"].strip() or None,
    )


def parse_rows(rows: Iterable[dict[str, str]]) -> list[NotionExpense]:
    return [parse_row(r) for r in rows]


def read_csv(path: Path) -> list[NotionExpense]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return parse_rows(csv.DictReader(f))


# ── Emparejar transferencias ─────────────────────────────────────────────────────────────

TRANSFER_CATEGORIES = {"Abono -> Tarjeta", "Credit card payments"}
CREDIT_CARD_CLOSING_DAY = {"BCP Crédito": 10}  # verificado con los cronogramas oficiales (fase 0)


def pair_transfers(rows: list[NotionExpense], max_days: int = 3) -> dict[int, uuid.UUID]:
    """Une las dos patas de cada transferencia: devuelve {índice de fila: transfer_id}.

    Dos filas son la misma transferencia si las dos tienen categoría de transferencia, montos
    opuestos (-10 y +10), la misma moneda, medios de pago distintos y como mucho `max_days`
    días de diferencia. Las filas sin pareja quedan sin transfer_id: no se inventa la otra pata.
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


# ── Importar a Postgres ──────────────────────────────────────────────────────────────────


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def import_into_db(session: "AsyncSession", user_id: int, path: Path) -> dict[str, int]:
    """Guarda el CSV de Notion como movimientos del usuario. Devuelve un pequeño resumen.

    - Crea las categorías y medios de pago que aparezcan en el CSV y no existan todavía.
      La moneda por defecto de cada medio de pago es la que más usé con él.
    - El billing cycle de Notion (texto libre) se descarta y se recalcula con finora.billing.
    - Usa el hash del archivo: si ya importé exactamente este CSV, no lo vuelve a importar.
    """
    from finora import repository
    from finora.billing import statement_date
    from finora.db.models import Transaction

    digest = file_sha256(path)
    if await repository.file_already_imported(session, user_id, digest):
        raise FileExistsError("Este CSV ya se importó (mismo hash).")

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
        "movimientos": len(rows),
        "categorías": len(categories),
        "medios de pago": len(methods),
        "transferencias emparejadas": len(transfer_ids) // 2,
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

    parser = argparse.ArgumentParser(description="Importa el CSV de Notion a Postgres.")
    parser.add_argument("--file", type=Path, default=Path("data/private/notion_expenses.csv"))
    parser.add_argument("--user", type=int, help="id de Telegram (por defecto, el único de ALLOWED_USER_IDS)")
    args = parser.parse_args()
    allowed = get_settings().allowed_ids
    user = args.user or (next(iter(allowed)) if len(allowed) == 1 else None)
    if user is None:
        parser.error("indica --user <id de Telegram> o pon un único id en ALLOWED_USER_IDS")
    print(f"Importando {args.file} para el usuario {user}…")
    asyncio.run(_main(user, args.file))
