"""Whatever waits for my answer: drafts without a category, photos with an unconfirmed payment method,
half-reviewed PDFs.

They live in **Postgres** (table `pending`), not in memory. Render stops the server when nobody uses
it and the memory is lost: I send a photo, come back 20 minutes later to tap the category, and the
draft has to be there.

- **Short id:** each pending item has an 8-character id that travels in the Telegram buttons
  (callback_data allows 64 bytes at most, so the whole draft doesn't fit).
- **Immediate writes:** `add`, `save` and `pop` write to the database right away. If a handler
  changes the object (e.g. I choose another payment method), it has to call `save` afterwards.
- **Serialization:** the object is stored with `pickle` (a half-reviewed PDF is a big object, with
  database rows inside). `pickle` can run code when reading, so each object is **signed with HMAC**:
  only what the bot itself wrote is read. If someone put data in the table without the key, the
  signature wouldn't match and it would be treated as expired.
- **24 h:** whatever nobody touched in a day is deleted.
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
    """The transactions read from a photo, while I confirm their payment method (one tap per photo)."""

    drafts: list[Draft]


@dataclass
class Pending[T]:
    user_id: int
    value: T


def _session() -> AsyncSession:
    return async_session_factory()()


@lru_cache
def _key() -> bytes:
    """The signing key comes from the bot token: it is secret and already exists (no extra key to look after)."""
    token = get_settings().telegram_bot_token
    seed = token.get_secret_value().encode() if token else b"finora-dev"
    return hashlib.sha256(b"finora-pending:" + seed).digest()


def _dump(value: object) -> bytes:
    data = pickle.dumps(value)
    return hmac.digest(_key(), data, "sha256") + data  # 32 bytes of signature + the object


def _load(blob: bytes) -> object | None:
    signature, data = blob[:32], blob[32:]
    if not hmac.compare_digest(signature, hmac.digest(_key(), data, "sha256")):
        log.warning("Pending item with an invalid signature: ignored")
        return None
    return pickle.loads(data)


class PendingStore[T]:
    def __init__(self, kind: str) -> None:
        self.kind = kind  # draft / photo / resent / import: an id of one kind is useless in another

    async def add(self, user_id: int, value: T) -> str:
        pending_id = secrets.token_urlsafe(6)  # 8 characters, impossible to guess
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
                    PendingItem.user_id == user_id,  # nobody touches other people's drafts
                    PendingItem.created_at > text(f"now() - interval '{TTL_HOURS} hours'"),
                )
            )
        if item is None or (value := _load(item.data)) is None:
            return None
        return Pending(item.user_id, value)

    async def save(self, pending_id: str, value: T) -> None:
        """Saves the changes to an object that was already there (without renewing its 24 h)."""
        async with _session() as s, s.begin():
            await s.execute(update(PendingItem).where(PendingItem.id == pending_id).values(data=_dump(value)))

    async def pop(self, pending_id: str) -> None:
        async with _session() as s, s.begin():
            await s.execute(delete(PendingItem).where(PendingItem.id == pending_id))


async def prune(s: AsyncSession) -> None:
    await s.execute(delete(PendingItem).where(PendingItem.created_at < text(f"now() - interval '{TTL_HOURS} hours'")))
