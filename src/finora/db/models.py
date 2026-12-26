"""Las 4 tablas de Finora (docs/plan.md §4). Cada clase es una tabla y cada atributo una columna.

    users ─┬─< payment_methods
           ├─< categories
           └─< transactions >── payment_methods, categories

Borrar un usuario borra en cascada todo lo suyo (`/borrar`).

Más 2 tablas de trabajo del bot, que no son datos de finanzas:
- `pending`: lo que espera un toque mío (borradores, fotos, PDFs a medio revisar). En Render
  la memoria se borra cuando el servidor se apaga, así que viven aquí. Se borran a las 24 h.
- `processed_updates`: los mensajes de Telegram ya atendidos, para no atender dos veces uno reenviado.
"""

import datetime as dt
import uuid
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # el id de Telegram
    sheet_id: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    payment_methods: Mapped[list["PaymentMethod"]] = relationship(back_populates="user")
    categories: Mapped[list["Category"]] = relationship(back_populates="user")


class PaymentMethod(Base):
    """N26, BNP Paribas, Revolut, BCP, BCP Crédito, Efectivo…"""

    __tablename__ = "payment_methods"
    __table_args__ = (UniqueConstraint("user_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(50))
    default_currency: Mapped[str] = mapped_column(String(3))
    card_last4: Mapped[str | None] = mapped_column(String(4))
    # Solo tarjetas de crédito: día de cierre del ciclo (BCP Crédito = 10). Ver finora/billing.py.
    statement_day: Mapped[int | None] = mapped_column(SmallInteger)

    user: Mapped[User] = relationship(back_populates="payment_methods")


class Category(Base):
    __tablename__ = "categories"
    __table_args__ = (UniqueConstraint("user_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(50))
    # True para "Abono -> Tarjeta" y "Credit card payments": mover dinero entre mis cuentas
    # no es gastar, así que los resúmenes de gasto excluyen estas categorías.
    is_transfer: Mapped[bool] = mapped_column(default=False)

    user: Mapped[User] = relationship(back_populates="categories")


class Transaction(Base):
    """Un movimiento: equivale a una fila de mi Notion.

    Ojo: los tipos van como `dt.date` (no `date`) porque la columna se llama `date` y, dentro
    de la clase, taparía al tipo. Ese error hacía que `statement_date` saliera NOT NULL.
    """

    __tablename__ = "transactions"
    __table_args__ = (
        CheckConstraint("currency IN ('EUR', 'PEN', 'USD')", name="currency_known"),
        CheckConstraint("amount <> 0", name="amount_not_zero"),
        Index("ix_transactions_user_date", "user_id", "date"),
        Index("ix_transactions_transfer", "transfer_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    description: Mapped[str] = mapped_column(Text)  # "Expense" en Notion
    raw_description: Mapped[str | None] = mapped_column(Text)  # lo que dijo el banco o la boleta
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))  # con signo: negativo = gasto
    currency: Mapped[str] = mapped_column(String(3))
    date: Mapped[dt.date] = mapped_column(Date)
    category_id: Mapped[int] = mapped_column(ForeignKey("categories.id", ondelete="RESTRICT"))
    payment_method_id: Mapped[int | None] = mapped_column(ForeignKey("payment_methods.id", ondelete="RESTRICT"))
    statement_date: Mapped[dt.date | None] = mapped_column(Date)  # cierre del ciclo de la tarjeta
    transfer_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))  # une las 2 patas
    source: Mapped[str] = mapped_column(String(20))  # text / audio / photo / pdf / csv / notion
    file_hash: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    category: Mapped[Category] = relationship()
    payment_method: Mapped[PaymentMethod | None] = relationship()


class PendingItem(Base):
    """Un borrador u otra cosa que espera un toque mío. `data` es el objeto serializado y firmado
    (ver bot/pending.py). Sin clave foránea a `users`: puede existir antes que el usuario."""

    __tablename__ = "pending"
    __table_args__ = (Index("ix_pending_created", "created_at"),)

    id: Mapped[str] = mapped_column(String(16), primary_key=True)  # el id corto de los botones
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    kind: Mapped[str] = mapped_column(String(16))  # draft / photo / resent / import
    data: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProcessedUpdate(Base):
    """Un mensaje (update) de Telegram que ya empecé a atender."""

    __tablename__ = "processed_updates"

    update_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
