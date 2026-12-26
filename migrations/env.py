"""Alembic: aplica las migraciones (cambios versionados del esquema) a la base de datos.

La URL sale de finora.config (es decir, de .env), no de alembic.ini, para tener un solo
lugar con secretos. `target_metadata` permite que `alembic revision --autogenerate`
compare los modelos de finora.db.models con la base y escriba la migración.
"""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from finora.config import get_settings
from finora.db.models import Base

config = context.config
# "%" se duplica: el archivo de configuración de Alembic lo trata como carácter especial.
config.set_main_option("sqlalchemy.url", get_settings().database_url.replace("%", "%%"))
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}), prefix="sqlalchemy.", poolclass=pool.NullPool
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
