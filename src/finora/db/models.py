"""Finora's 4 tables (docs/plan.md §4). Each class is a table and each attribute a column.

    users ─┬─< payment_methods
           ├─< categories
           └─< transactions >── payment_methods, categories

Deleting a user deletes everything of theirs in cascade.

Plus 2 working tables of the bot, which are not financial data:
- `pending`: whatever waits for a tap of mine (drafts, photos, half-reviewed PDFs). On Render the
  memory is lost when the server stops, so they live here. They are deleted after 24 h.
- `processed_updates`: the Telegram messages already handled, so a repeated one isn't handled twice.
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

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # the Telegram id
    sheet_id: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    payment_methods: Mapped[list["PaymentMethod"]] = relationship(back_populates="user")
    categories: Mapped[list["Category"]] = relationship(back_populates="user")


class PaymentMethod(Base):
    """N26, BNP Paribas, Revolut, BCP, BCP Credit, Cash…"""

    __tablename__ = "payment_methods"
    __table_args__ = (UniqueConstraint("user_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(50))
    default_currency: Mapped[str] = mapped_column(String(3))
    card_last4: Mapped[str | None] = mapped_column(String(4))
    # Credit cards only: closing day of the cycle (BCP Credit = 10). See finora/billing.py.
    statement_day: Mapped[int | None] = mapped_column(SmallInteger)

    user: Mapped[User] = relationship(back_populates="payment_methods")


class Category(Base):
    __tablename__ = "categories"
    __table_args__ = (UniqueConstraint("user_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(50))
    # True for "Own transfer" and "Credit card payments": moving money between my own accounts is
    # not spending, so the spending summaries exclude these categories.
    is_transfer: Mapped[bool] = mapped_column(default=False)

    user: Mapped[User] = relationship(back_populates="categories")


class Transaction(Base):
    """A transaction: the equivalent of one row in my Notion.

    Note: types are written `dt.date` (not `date`) because the column is called `date` and, inside the
    class, it would hide the type. That mistake made `statement_date` come out as NOT NULL.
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
    description: Mapped[str] = mapped_column(Text)  # "Expense" in Notion
    raw_description: Mapped[str | None] = mapped_column(Text)  # what the bank or the receipt said
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))  # signed: negative = spending
    currency: Mapped[str] = mapped_column(String(3))
    date: Mapped[dt.date] = mapped_column(Date)
    category_id: Mapped[int] = mapped_column(ForeignKey("categories.id", ondelete="RESTRICT"))
    payment_method_id: Mapped[int | None] = mapped_column(ForeignKey("payment_methods.id", ondelete="RESTRICT"))
    statement_date: Mapped[dt.date | None] = mapped_column(Date)  # closing date of the card's cycle
    transfer_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))  # joins the 2 legs
    source: Mapped[str] = mapped_column(String(20))  # text / audio / photo / pdf / csv / notion
    file_hash: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    category: Mapped[Category] = relationship()
    payment_method: Mapped[PaymentMethod | None] = relationship()


class PendingItem(Base):
    """A draft or anything else waiting for a tap of mine. `data` is the serialized, signed object (see
    bot/pending.py). No foreign key to `users`: it can exist before the user does."""

    __tablename__ = "pending"
    __table_args__ = (Index("ix_pending_created", "created_at"),)

    id: Mapped[str] = mapped_column(String(16), primary_key=True)  # the short id in the buttons
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    kind: Mapped[str] = mapped_column(String(16))  # draft / photo / resent / import
    data: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProcessedUpdate(Base):
    """A Telegram message (update) that I already started to handle."""

    __tablename__ = "processed_updates"

    update_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
