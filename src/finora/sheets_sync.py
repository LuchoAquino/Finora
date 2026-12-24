"""Sincronizar mi Sheet después de cada cambio, sin frenar al bot.

    guardo / borro algo ──▶ schedule(uid) ──(3 s sin más cambios)──▶ sync_user(uid) ──▶ Sheet

- **Agrupado (debounce):** importar un PDF o confirmar 10 tarjetas seguidas dispara UNA sola
  escritura, no 10. Google permite ~60 escrituras por minuto y cada sincronización hace 2.
- **En segundo plano:** gspread es síncrono, así que corre en un hilo (`asyncio.to_thread`).
  El mensaje "✅ Guardado" llega al instante; el Sheet se actualiza unos segundos después.
- **Si falla** (Google caído, me quitaron el acceso), queda en el log y no rompe nada: la
  base de datos ya tiene el cambio y la próxima sincronización (o /sincronizar) lo pone al día.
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
    """Reescribe el Sheet del usuario con lo que hay en la base. Devuelve cuántas filas escribió
    (None si no tiene Sheet conectado). Con `setup=True` además crea/repara las pestañas."""
    async with async_session_factory()() as s:
        sheet_id = sheet_id or await repository.get_sheet(s, user_id)
        if not sheet_id:
            return None
        rows = await repository.sheet_rows(s, user_id)
        transfers = await repository.transfer_category_names(s, user_id)

    def write() -> None:
        spreadsheet = sheets.open_sheet(get_settings(), sheet_id)
        if setup:
            sheets.setup(spreadsheet, transfers)
        sheets.write_movements(spreadsheet, rows)

    await asyncio.to_thread(write)
    return len(rows)


def schedule(user_id: int) -> None:
    """Pide una sincronización en unos segundos. Si ya había una esperando, la reemplaza."""
    if (task := _pending.get(user_id)) and not task.done():
        task.cancel()
    _pending[user_id] = asyncio.create_task(_later(user_id))


async def _later(user_id: int) -> None:
    try:
        await asyncio.sleep(DELAY_SECONDS)
        count = await sync_user(user_id)
        if count is not None:
            log.info("Sheet sincronizado: %d movimientos", count)
    except asyncio.CancelledError:
        pass  # llegó otro cambio: lo sincroniza la tarea nueva
    except Exception:
        log.exception("No pude sincronizar el Sheet (la base de datos ya tiene el cambio)")
