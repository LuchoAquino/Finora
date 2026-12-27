"""Keeps my Sheet in sync after each change, without slowing the bot down.

    I save / delete something ──▶ schedule(uid) ──(3 s without more changes)──▶ sync_user(uid) ──▶ Sheet

- **Grouped (debounce):** importing a PDF or confirming 10 cards in a row triggers ONE write, not
  10. Google allows ~60 writes per minute and each sync makes 2.
- **In the background:** gspread is synchronous, so it runs in a thread (`asyncio.to_thread`).
  The "✅ Saved" message arrives instantly; the Sheet is updated a few seconds later.
- **If it fails** (Google is down, access was removed), it goes to the log and breaks nothing: the
  database already has the change, and the next sync (or /sync) brings the Sheet up to date.
"""

import asyncio
import logging

from finora import repository, sheets
from finora.config import get_settings
from finora.db.session import async_session_factory

log = logging.getLogger(__name__)
DELAY_SECONDS = 3.0
_pending: dict[int, asyncio.Task] = {}


async def sync_user(user_id: int, sheet_id: str | None = None, setup: bool = False) -> int | None:
    """Rewrites the user's Sheet with what is in the database. Returns how many rows it wrote (None if
    no Sheet is connected). With `setup=True` it also creates/repairs the tabs."""
    async with async_session_factory()() as s:
        sheet_id = sheet_id or await repository.get_sheet(s, user_id)
        if not sheet_id:
            return None
        rows = await repository.sheet_rows(s, user_id)
        transfers = await repository.transfer_category_names(s, user_id)

    def write() -> None:
        spreadsheet = sheets.open_sheet(get_settings(), sheet_id)
        if setup or sheets.needs_setup(spreadsheet):
            sheets.setup(spreadsheet, transfers)
        sheets.write_movements(spreadsheet, rows)

    await asyncio.to_thread(write)
    return len(rows)


def schedule(user_id: int) -> None:
    """Asks for a sync in a few seconds. If one was already waiting, it replaces it."""
    if (task := _pending.get(user_id)) and not task.done():
        task.cancel()
    _pending[user_id] = asyncio.create_task(_later(user_id))


async def _later(user_id: int) -> None:
    try:
        await asyncio.sleep(DELAY_SECONDS)
        count = await sync_user(user_id)
        if count is not None:
            log.info("Sheet synced: %d transactions", count)
    except asyncio.CancelledError:
        pass  # another change came in: the new task will sync it
    except Exception:
        log.exception("Could not sync the Sheet (the database already has the change)")
