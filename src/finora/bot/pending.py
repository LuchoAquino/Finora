"""Borradores esperando a que elija la categoría.

Viven en memoria (un diccionario), no en Postgres: a la base de datos solo llega lo confirmado.
Cada borrador tiene un id corto que viaja en los botones de Telegram (callback_data admite
como máximo 64 bytes, así que no cabe el borrador entero).

Límite asumido en la v1: si el bot se reinicia, los borradores sin confirmar se pierden y
hay que reenviar el mensaje. Se limpian solos a las 24 h.
"""

import secrets
import time
from dataclasses import dataclass, field

from finora.parsing import Draft

TTL_SECONDS = 24 * 3600


@dataclass
class Pending:
    user_id: int
    draft: Draft
    created: float = field(default_factory=time.time)


class PendingStore:
    def __init__(self) -> None:
        self._items: dict[str, Pending] = {}

    def add(self, user_id: int, draft: Draft) -> str:
        self._prune()
        pending_id = secrets.token_urlsafe(6)  # 8 caracteres, imposible de adivinar
        self._items[pending_id] = Pending(user_id, draft)
        return pending_id

    def get(self, pending_id: str, user_id: int) -> Pending | None:
        item = self._items.get(pending_id)
        return item if item and item.user_id == user_id else None  # nadie toca borradores ajenos

    def pop(self, pending_id: str) -> None:
        self._items.pop(pending_id, None)

    def _prune(self) -> None:
        limit = time.time() - TTL_SECONDS
        for key in [k for k, v in self._items.items() if v.created < limit]:
            del self._items[key]
