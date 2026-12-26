"""Lo que espera una respuesta mía: borradores sin categoría, fotos sin confirmar el medio, PDFs a
medio revisar.

Viven en **Postgres** (tabla `pending`), no en memoria. En Render el servidor se apaga cuando
nadie lo usa y la memoria se pierde: mando una foto, vuelvo en 20 minutos a tocar la
categoría, y el borrador tiene que seguir ahí.

- **Id corto:** cada cosa pendiente tiene un id de 8 caracteres que viaja en los botones de
  Telegram (callback_data admite como máximo 64 bytes, así que no cabe el borrador entero).
- **Escritura inmediata:** `add`, `save` y `pop` escriben en la base al momento. Si un handler
  cambia el objeto (p. ej. elijo otro medio de pago), tiene que llamar a `save` después.
- **Serialización:** el objeto va con `pickle` (un PDF a medio revisar es un objeto grande, con
  filas de la base adentro). `pickle` puede ejecutar código al leer, así que cada objeto va
  **firmado con HMAC**: solo se lee lo que escribió el propio bot. Si alguien metiera datos en
  la tabla sin la clave, la firma no coincide y se trata como expirado.
- **24 h:** lo que nadie tocó en un día se borra solo.
"""

import hashlib
import hmac
import logging
import pickle
import secrets
from dataclasses import dataclass
from functools import lru_cache

from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from finora.config import get_settings
from finora.db.models import PendingItem
from finora.db.session import async_session_factory
from finora.parsing import Draft

log = logging.getLogger(__name__)
TTL_HOURS = 24


@dataclass
class PhotoBatch:
    """Los movimientos leídos de una foto, mientras confirmo su medio de pago (un toque por foto)."""

    drafts: list[Draft]


@dataclass
class Pending[T]:
    user_id: int
    value: T


def _session() -> AsyncSession:
    return async_session_factory()()


@lru_cache
def _key() -> bytes:
    """La clave de la firma sale del token del bot: es secreto y ya existe (no hay otra clave que cuidar)."""
    token = get_settings().telegram_bot_token
    seed = token.get_secret_value().encode() if token else b"finora-dev"
    return hashlib.sha256(b"finora-pending:" + seed).digest()


def _dump(value: object) -> bytes:
    data = pickle.dumps(value)
    return hmac.digest(_key(), data, "sha256") + data  # 32 bytes de firma + el objeto


def _load(blob: bytes) -> object | None:
    signature, data = blob[:32], blob[32:]
    if not hmac.compare_digest(signature, hmac.digest(_key(), data, "sha256")):
        log.warning("Pendiente con firma inválida: se ignora")
        return None
    return pickle.loads(data)


class PendingStore[T]:
    def __init__(self, kind: str) -> None:
        self.kind = kind  # draft / photo / resent / import: un id de un tipo no sirve en otro

    async def add(self, user_id: int, value: T) -> str:
        pending_id = secrets.token_urlsafe(6)  # 8 caracteres, imposible de adivinar
        async with _session() as s, s.begin():
            await prune(s)
            s.add(PendingItem(id=pending_id, user_id=user_id, kind=self.kind, data=_dump(value)))
        return pending_id

    async def get(self, pending_id: str, user_id: int) -> Pending[T] | None:
        async with _session() as s:
            item = await s.scalar(
                select(PendingItem).where(
                    PendingItem.id == pending_id,
                    PendingItem.kind == self.kind,
                    PendingItem.user_id == user_id,  # nadie toca borradores ajenos
                    PendingItem.created_at > text(f"now() - interval '{TTL_HOURS} hours'"),
                )
            )
        if item is None or (value := _load(item.data)) is None:
            return None
        return Pending(item.user_id, value)

    async def save(self, pending_id: str, value: T) -> None:
        """Guarda los cambios de un objeto que ya estaba (sin renovar sus 24 h)."""
        async with _session() as s, s.begin():
            await s.execute(update(PendingItem).where(PendingItem.id == pending_id).values(data=_dump(value)))

    async def pop(self, pending_id: str) -> None:
        async with _session() as s, s.begin():
            await s.execute(delete(PendingItem).where(PendingItem.id == pending_id))


async def prune(s: AsyncSession) -> None:
    await s.execute(delete(PendingItem).where(PendingItem.created_at < text(f"now() - interval '{TTL_HOURS} hours'")))
