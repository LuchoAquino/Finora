"""english names

The bot is now in English, so the categories and payment methods it relies on get English names.
Only the names change: ids, transactions and amounts stay the same. If a user already has something
with the new name, theirs is left alone.

Revision ID: 4c1d9e7a52bf
Revises: 7e24ad4190e2
Create Date: 2026-12-27 12:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = "4c1d9e7a52bf"
down_revision: Union[str, Sequence[str], None] = "7e24ad4190e2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

RENAMES = [
    ("categories", "Abono", "Income"),
    ("categories", "Abono -> Tarjeta", "Own transfer"),
    ("payment_methods", "Efectivo", "Cash"),
    ("payment_methods", "BCP Crédito", "BCP Credit"),
]


def _rename(table: str, old: str, new: str) -> None:
    op.execute(
        sa.text(
            f"UPDATE {table} t SET name = :new WHERE t.name = :old "
            f"AND NOT EXISTS (SELECT 1 FROM {table} x WHERE x.user_id = t.user_id AND x.name = :new)"
        ).bindparams(old=old, new=new)
    )


def upgrade() -> None:
    for table, spanish, english in RENAMES:
        _rename(table, spanish, english)


def downgrade() -> None:
    for table, spanish, english in RENAMES:
        _rename(table, english, spanish)
