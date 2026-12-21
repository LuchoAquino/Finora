"""Conexión a Postgres.

El bot es asíncrono (aiogram atiende muchos mensajes a la vez sin bloquearse), así que usa
un engine async. Los scripts (importar Notion, migraciones) usan la misma URL en modo síncrono.
"""

from functools import lru_cache

from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session, sessionmaker

from finora.config import get_settings


@lru_cache
def async_session_factory() -> async_sessionmaker[AsyncSession]:
    engine = create_async_engine(get_settings().database_url, pool_pre_ping=True)
    return async_sessionmaker(engine, expire_on_commit=False)


@lru_cache
def sync_session_factory() -> sessionmaker[Session]:
    return sessionmaker(create_engine(get_settings().database_url, pool_pre_ping=True))
