"""Starts the bot.

make bot                              → polling, on my PC (Ctrl+C to stop)
make webhook-off                      → disconnects production, so `make bot` can be used
python -m finora.bot --webhook        → web server for Render (what the Dockerfile runs)
"""

import asyncio
import contextlib
import logging
import sys

from aiohttp import web

from finora.bot.app import ALLOWED_UPDATES, COMMANDS, make_bot, make_dispatcher, make_web_app
from finora.config import get_settings


async def polling() -> None:
    settings = get_settings()
    if not settings.allowed_ids:
        logging.warning("ALLOWED_USER_IDS is empty: anyone can use the bot (and spend your quota).")
    bot = make_bot(settings)
    dp = make_dispatcher(webhook=False)
    if (info := await bot.get_webhook_info()).url:
        # With a webhook set (production), Telegram doesn't allow polling. I don't remove it on my own:
        # that would switch off the bot on Render without warning.
        await bot.session.close()
        raise SystemExit(
            f"This bot is in production ({info.url}).\n"
            "To use it on your PC: make webhook-off. To go back to production: restart the service on Render."
        )
    await bot.set_my_commands(COMMANDS)  # Telegram's "/" menu
    me = await bot.get_me()
    logging.info("Finora listening as @%s (Ctrl+C to stop)", me.username)
    await dp.start_polling(bot, allowed_updates=ALLOWED_UPDATES)


async def webhook_off() -> None:
    async with make_bot(get_settings()) as bot:
        await bot.delete_webhook()  # Telegram keeps the messages that arrive meanwhile (24 h)
    print("Production disconnected: you can use make bot now. To go back, restart the service on Render.")


def webhook() -> None:
    settings = get_settings()
    app = make_web_app(make_bot(settings), make_dispatcher(webhook=True), settings)
    web.run_app(app, host="0.0.0.0", port=settings.port, print=None, access_log=None)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if "--webhook" in sys.argv:
        webhook()
    elif "--webhook-off" in sys.argv:
        asyncio.run(webhook_off())
    else:
        with contextlib.suppress(KeyboardInterrupt):  # Ctrl+C without a traceback
            asyncio.run(polling())
