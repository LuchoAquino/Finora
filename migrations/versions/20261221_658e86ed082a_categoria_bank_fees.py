"""categoria bank fees

Los usuarios nuevos ya la reciben en repository.DEFAULT_CATEGORIES; esta migración se la da
a los que ya existían (ensure_user solo siembra categorías al crear el usuario).
Cuenta como gasto (is_transfer = false): el ITF y las comisiones son dinero que sale de verdad.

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
    # Solo borra la categoría donde no tiene movimientos: nunca se pierden datos al bajar.
    op.execute(
        """
        DELETE FROM categories c
        WHERE c.name = 'Bank fees'
          AND NOT EXISTS (SELECT 1 FROM transactions t WHERE t.category_id = c.id)
        """
    )
