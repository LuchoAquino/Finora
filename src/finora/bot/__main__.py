"""Arranca el bot: `make bot` (= `uv run python -m finora.bot`).

En desarrollo usa *long polling*: el bot pregunta a Telegram "¿hay mensajes nuevos?" en un
bucle. No necesita URL pública, así que funciona en mi PC. En producción (fase 6) se cambia
a *webhook*: Telegram llama a una URL del servidor cuando llega un mensaje.
"""

import asyncio
import contextlib
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand

from finora.bot.handlers import router
from finora.config import get_settings

COMMANDS = [
    BotCommand(command="resumen", description="Gastos del mes por categoría"),
    BotCommand(command="deshacer", description="Borra lo último que registraste"),
    BotCommand(command="medios", description="Tus medios de pago"),
    BotCommand(command="conectar", description="Conecta tu Google Sheet"),
    BotCommand(command="sincronizar", description="Reescribe tu Google Sheet ahora"),
    BotCommand(command="help", description="Cómo usar Finora"),
]


async def main() -> None:
    settings = get_settings()
    if not settings.telegram_bot_token:
        raise SystemExit("Falta TELEGRAM_BOT_TOKEN en .env")
    if not settings.allowed_ids:
        logging.warning("ALLOWED_USER_IDS está vacío: cualquiera puede usar el bot (y gastar tu cuota).")
    bot = Bot(settings.telegram_bot_token.get_secret_value(), default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.include_router(router)
    await bot.set_my_commands(COMMANDS)  # el menú "/" de Telegram
    me = await bot.get_me()
    logging.info("Finora escuchando como @%s (Ctrl+C para parar)", me.username)
    await dp.start_polling(bot)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("LiteLLM").setLevel(logging.WARNING)
    with contextlib.suppress(KeyboardInterrupt):  # Ctrl+C para sin traceback
        asyncio.run(main())
