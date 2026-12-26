"""Arma el bot de Telegram en sus dos modos.

- **Polling** (`make bot`, en mi PC): el bot pregunta a Telegram "¿hay mensajes nuevos?" en un
  bucle. No necesita URL pública.
- **Webhook** (producción, en Render): Telegram llama a `POST /telegram` cuando llega un mensaje.
  Render apaga el servidor tras 15 min sin peticiones y la siguiente lo despierta: por eso los
  borradores viven en Postgres (`bot/pending.py`) y no en memoria.
"""

import hashlib
import hmac
import logging

from aiogram import BaseMiddleware, Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand, Update
from aiogram.webhook.aiohttp_server import SimpleRequestHandler
from aiohttp import web
from sqlalchemy import delete, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from finora.bot.handlers import router
from finora.config import Settings
from finora.db.models import ProcessedUpdate
from finora.db.session import async_session_factory

log = logging.getLogger(__name__)
WEBHOOK_PATH = "/telegram"
ALLOWED_UPDATES = ["message", "callback_query"]  # lo único que usa el bot: Telegram no manda lo demás

COMMANDS = [
    BotCommand(command="resumen", description="Gastos del mes por categoría"),
    BotCommand(command="deshacer", description="Borra lo último que registraste"),
    BotCommand(command="medios", description="Tus medios de pago"),
    BotCommand(command="conectar", description="Conecta tu Google Sheet"),
    BotCommand(command="sincronizar", description="Reescribe tu Google Sheet ahora"),
    BotCommand(command="help", description="Cómo usar Finora"),
]


def make_bot(settings: Settings) -> Bot:
    if not settings.telegram_bot_token:
        raise SystemExit("Falta TELEGRAM_BOT_TOKEN")
    return Bot(settings.telegram_bot_token.get_secret_value(), default=DefaultBotProperties(parse_mode=ParseMode.HTML))


def make_dispatcher(webhook: bool) -> Dispatcher:
    dp = Dispatcher()
    if webhook:
        dp.update.outer_middleware(OncePerUpdate())
    dp.include_router(router)
    return dp


# ── Webhook ──────────────────────────────────────────────────────────────────────────────


def _session() -> AsyncSession:
    return async_session_factory()()


async def first_time(update_id: int) -> bool:
    """¿Es la primera vez que veo este mensaje? Mientras el servidor despierta (~1 min), Telegram
    puede reenviar el mismo mensaje; sin esto, un gasto se guardaría dos veces."""
    async with _session() as s, s.begin():
        await s.execute(delete(ProcessedUpdate).where(ProcessedUpdate.created_at < text("now() - interval '2 days'")))
        inserted = await s.scalar(
            insert(ProcessedUpdate)
            .values(update_id=update_id)
            .on_conflict_do_nothing()
            .returning(ProcessedUpdate.update_id)
        )
    return inserted is not None


class OncePerUpdate(BaseMiddleware):
    """Atiende cada mensaje de Telegram una sola vez."""

    async def __call__(self, handler, event: Update, data: dict):
        if not await first_time(event.update_id):
            log.info("Update %d repetido: ya lo atendí", event.update_id)
            return None
        return await handler(event, data)


def webhook_secret(settings: Settings) -> str:
    """Lo que Telegram manda en cada llamada para probar que es él. Sale del token del bot: es
    secreto, siempre el mismo, y así no hay otra clave que configurar."""
    token = settings.telegram_bot_token.get_secret_value()
    return hmac.new(token.encode(), b"finora-webhook", hashlib.sha256).hexdigest()


async def health(_: web.Request) -> web.Response:
    """Para comprobar que el servidor está vivo. No toca la base: así Neon puede dormir."""
    return web.Response(text="ok")


def make_web_app(bot: Bot, dp: Dispatcher, settings: Settings) -> web.Application:
    # Mientras no existan los límites por usuario, el bot no puede quedar abierto a cualquiera.
    if not settings.allowed_ids:
        raise SystemExit("Falta ALLOWED_USER_IDS: cualquiera podría usar el bot y gastar tu cuota de IA")

    async def connect(_: web.Application) -> None:
        """Le dice a Telegram dónde está el bot. En cada arranque: es rápido y siempre queda bien."""
        if not settings.render_external_url:
            return  # la imagen probada fuera de Render
        try:
            await bot.set_webhook(
                settings.render_external_url.rstrip("/") + WEBHOOK_PATH,
                secret_token=webhook_secret(settings),
                allowed_updates=ALLOWED_UPDATES,
                max_connections=4,  # el servidor gratis es chico: pocos mensajes a la vez
            )
            await bot.set_my_commands(COMMANDS)  # el menú "/" de Telegram
        except Exception:
            log.exception("No pude registrar el webhook: si ya estaba puesto, el bot funciona igual")

    async def disconnect(_: web.Application) -> None:
        await bot.session.close()

    app = web.Application()
    app.router.add_get("/health", health)
    # Rechaza (401) toda llamada sin el header X-Telegram-Bot-Api-Secret-Token correcto.
    SimpleRequestHandler(dp, bot, secret_token=webhook_secret(settings)).register(app, path=WEBHOOK_PATH)
    app.on_startup.append(connect)
    app.on_cleanup.append(disconnect)
    return app
