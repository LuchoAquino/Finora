"""Builds the Telegram bot in its two modes.

- **Polling** (`make bot`, on my PC): the bot asks Telegram "any new messages?" in a loop. It needs
  no public URL.
- **Webhook** (production, on Render): Telegram calls `POST /telegram` when a message arrives.
  Render stops the server after 15 min without requests and the next one wakes it up: that is why
  drafts live in Postgres (`bot/pending.py`) and not in memory.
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
ALLOWED_UPDATES = ["message", "callback_query"]  # all the bot uses: Telegram doesn't send the rest

COMMANDS = [
    BotCommand(command="summary", description="This month's spending by category"),
    BotCommand(command="undo", description="Delete the last thing you saved"),
    BotCommand(command="methods", description="Your payment methods"),
    BotCommand(command="connect", description="Connect your Google Sheet"),
    BotCommand(command="sync", description="Rewrite your Google Sheet now"),
    BotCommand(command="help", description="How to use Finora"),
]


def make_bot(settings: Settings) -> Bot:
    if not settings.telegram_bot_token:
        raise SystemExit("TELEGRAM_BOT_TOKEN is missing")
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
    """Is this the first time I see this message? While the server wakes up (~1 min), Telegram may
    send the same message again; without this, an expense would be saved twice."""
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
    """Handles each Telegram message only once."""

    async def __call__(self, handler, event: Update, data: dict):
        if not await first_time(event.update_id):
            log.info("Update %d is repeated: already handled", event.update_id)
            return None
        return await handler(event, data)


def webhook_secret(settings: Settings) -> str:
    """What Telegram sends in each call to prove it is Telegram. It is derived from the bot token: it is
    secret, always the same, and there is no extra key to configure."""
    token = settings.telegram_bot_token.get_secret_value()
    return hmac.new(token.encode(), b"finora-webhook", hashlib.sha256).hexdigest()


async def health(_: web.Request) -> web.Response:
    """To check that the server is alive. It doesn't touch the database, so Neon can sleep."""
    return web.Response(text="ok")


def make_web_app(bot: Bot, dp: Dispatcher, settings: Settings) -> web.Application:
    # Until there are limits per user, the bot can't be left open to anyone.
    if not settings.allowed_ids:
        raise SystemExit("ALLOWED_USER_IDS is missing: anyone could use the bot and spend your AI quota")

    async def connect(_: web.Application) -> None:
        """Tells Telegram where the bot is. On every start: it is fast and always ends up right."""
        if not settings.render_external_url:
            return  # the image being tested outside Render
        try:
            await bot.set_webhook(
                settings.render_external_url.rstrip("/") + WEBHOOK_PATH,
                secret_token=webhook_secret(settings),
                allowed_updates=ALLOWED_UPDATES,
                max_connections=4,  # the free server is small: few messages at a time
            )
            await bot.set_my_commands(COMMANDS)  # Telegram's "/" menu
        except Exception:
            log.exception("Could not set the webhook: if it was already set, the bot still works")

    async def disconnect(_: web.Application) -> None:
        await bot.session.close()

    app = web.Application()
    app.router.add_get("/health", health)
    # Rejects (401) every call without the right X-Telegram-Bot-Api-Secret-Token header.
    SimpleRequestHandler(dp, bot, secret_token=webhook_secret(settings)).register(app, path=WEBHOOK_PATH)
    app.on_startup.append(connect)
    app.on_cleanup.append(disconnect)
    return app
