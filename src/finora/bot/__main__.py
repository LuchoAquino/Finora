"""Arranca el bot.

make bot                              → polling, en mi PC (Ctrl+C para parar)
make webhook-off                      → desconecta producción, para poder usar `make bot`
python -m finora.bot --webhook        → servidor web para Render (lo que corre el Dockerfile)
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
        logging.warning("ALLOWED_USER_IDS está vacío: cualquiera puede usar el bot (y gastar tu cuota).")
    bot = make_bot(settings)
    dp = make_dispatcher(webhook=False)
    if (info := await bot.get_webhook_info()).url:
        # Con un webhook puesto (producción), Telegram no deja hacer polling. No lo borro solo: eso
        # apagaría el bot de Render sin avisar.
        await bot.session.close()
        raise SystemExit(
            f"Este bot está en producción ({info.url}).\n"
            "Para usarlo en tu PC: make webhook-off. Para volver a producción: reinicia el servicio en Render."
        )
    await bot.set_my_commands(COMMANDS)  # el menú "/" de Telegram
    me = await bot.get_me()
    logging.info("Finora escuchando como @%s (Ctrl+C para parar)", me.username)
    await dp.start_polling(bot, allowed_updates=ALLOWED_UPDATES)


async def webhook_off() -> None:
    async with make_bot(get_settings()) as bot:
        await bot.delete_webhook()  # los mensajes que lleguen mientras tanto los guarda Telegram (24 h)
    print("Producción desconectada: ya puedes usar make bot. Para volver, reinicia el servicio en Render.")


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
        with contextlib.suppress(KeyboardInterrupt):  # Ctrl+C para sin traceback
            asyncio.run(polling())
