"""Connection to Postgres.

The bot is asynchronous (aiogram handles many messages at once without blocking), so it uses an async
engine. Migrations use the same URL in synchronous mode (migrations/env.py).
"""

from functools import lru_cache

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from finora.config import get_settings


@lru_cache
def async_session_factory() -> async_sessionmaker[AsyncSession]:
    # Neon (production) sleeps after 5 min without use and drops open connections: `pool_pre_ping`
    # tests each connection before using it and `pool_recycle` never reuses one older than ~4 min.
    # Small pool: a single server handles few messages at a time.
    engine = create_async_engine(
        get_settings().database_url, pool_pre_ping=True, pool_recycle=240, pool_size=3, max_overflow=2
    )
    return async_sessionmaker(engine, expire_on_commit=False)
