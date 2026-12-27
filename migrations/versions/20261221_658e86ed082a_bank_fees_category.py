"""bank fees category

New users already get it from repository.DEFAULT_CATEGORIES; this migration gives it to the ones that
already existed (ensure_user only adds categories when it creates the user).
It counts as spending (is_transfer = false): taxes and bank fees are money that really leaves.

Revision ID: 658e86ed082a
Revises: 6ad01478dd2c
Create Date: 2026-12-21 21:42:09.362184

"""

from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "658e86ed082a"
down_revision: Union[str, Sequence[str], None] = "6ad01478dd2c"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        INSERT INTO categories (user_id, name, is_transfer)
        SELECT id, 'Bank fees', false FROM users
        ON CONFLICT (user_id, name) DO NOTHING
        """
    )


def downgrade() -> None:
    # Only deletes the category where it has no transactions: a downgrade never loses data.
    op.execute(
        """
        DELETE FROM categories c
        WHERE c.name = 'Bank fees'
          AND NOT EXISTS (SELECT 1 FROM transactions t WHERE t.category_id = c.id)
        """
    )
