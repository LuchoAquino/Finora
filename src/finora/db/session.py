"""Conexión a Postgres.

El bot es asíncrono (aiogram atiende muchos mensajes a la vez sin bloquearse), así que usa
un engine async. Las migraciones usan la misma URL en modo síncrono (migrations/env.py).
"""

from functools import lru_cache

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from finora.config import get_settings


@lru_cache
def async_session_factory() -> async_sessionmaker[AsyncSession]:
    # Neon (producción) duerme tras 5 min sin uso y corta las conexiones abiertas: `pool_pre_ping`
    # prueba cada conexión antes de usarla y `pool_recycle` no reusa ninguna de más de ~4 min.
    # Pool chico: un solo servidor atiende pocos mensajes a la vez.
    engine = create_async_engine(
        get_settings().database_url, pool_pre_ping=True, pool_recycle=240, pool_size=3, max_overflow=2
    )
    return async_sessionmaker(engine, expire_on_commit=False)
