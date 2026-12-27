"""Qué hace el bot con cada mensaje y cada botón.

Flujo de un mensaje:
    audio ──▶ llm.transcribe (Whisper) ──┐
    texto ───────────────────────────────┴▶ quick_parse (sin LLM) ─▶ ¿lo entendió? ─no─▶ llm.extract
    foto  ──▶ llm.extract_image (visión) ─────────────────────────────────┐                  │
                                                                          └────────┬─────────┘
                                                                                   ▼
                                  un borrador por movimiento + ⭐ (CategorySuggester)
                                                         ▼
                                  tarjeta con botones de categoría
                                                         ▼
                        toco una categoría ──▶ ¿se parece a uno guardado? ──sí──▶ "¿Lo guardo igual?"
                                                         │ no
                                                         ▼
                                  se guarda en Postgres ──▶ "✅ Guardado"

Un PDF de estado de cuenta va por otro camino, sin IA (ver importers/statement.py):
    PDF ──▶ statements.read_statement (¿cuadra?) ──▶ plan_import ──▶ informe de verificación (no guarda nada)
        └─ solo si toco "Importar los que faltan": 🔁 repetidos ─▶ 🧺 grupos ─▶ ⭐ en lote ─▶ ❓ tarjetas
"""

import asyncio
import datetime as dt
import hashlib
import logging
import uuid
from decimal import Decimal
from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramRetryAfter
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from finora import repository, sheets, sheets_sync
from finora.billing import statement_date
from finora.bot.pending import PendingStore, PhotoBatch
from finora.bot.ui import (
    HELP,
    PHOTO_CONFIRMED,
    card,
    category_keyboard,
    duplicate_card,
    duplicate_card_keyboard,
    duplicate_warning,
    duplicate_warning_keyboard,
    duplicates_keyboard,
    duplicates_text,
    group_card,
    group_card_keyboard,
    groups_keyboard,
    groups_text,
    method_keyboard,
    money,
    photo_confirm_keyboard,
    photo_summary,
    report_keyboard,
    report_text,
    starred_keyboard,
    starred_text,
    yes_no_keyboard,
)
from finora.categorize import CategorySuggester
from finora.config import get_settings
from finora.db.models import Category, PaymentMethod, Transaction
from finora.db.session import async_session_factory
from finora.importers.statement import Classifier, StatementImport, lookup_window, plan_import
from finora.llm import LLMUnavailable, extract, extract_image, transcribe
from finora.parsing import Draft, normalize, quick_parse
from finora.statements import UnknownStatement, read_statement

log = logging.getLogger(__name__)
router = Router()
# Lo que espera un toque mío vive en Postgres (bot/pending.py): sobrevive a que el servidor se apague.
pending: PendingStore[Draft] = PendingStore("draft")  # borradores esperando categoría
photos: PendingStore[PhotoBatch] = PendingStore("photo")  # fotos esperando que confirme el medio de pago
# Foto ya registrada: ¿leerla igual? Se guarda el file_id de Telegram (para volver a bajarla), no la foto.
resent: PendingStore[tuple[str, str, str, str]] = PendingStore("resent")
imports: PendingStore[StatementImport] = PendingStore("import")  # PDFs a medio revisar

MAX_AUDIO_SECONDS = 120  # un gasto se dicta en segundos; más largo casi seguro no es un gasto
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_PDF_BYTES = 10 * 1024 * 1024
# Groq deja ~7.000 tokens de imagen por minuto (≈2 fotos). Con este candado, un álbum de fotos
# se procesa de a una en vez de todas a la vez y chocar con el límite.
vision_lock = asyncio.Lock()


def allowed(user_id: int) -> bool:
    ids = get_settings().allowed_ids
    return not ids or user_id in ids


def session() -> AsyncSession:
    return async_session_factory()()


# ── Comandos ─────────────────────────────────────────────────────────────────────────────


@router.message(CommandStart())
@router.message(Command("help", "ayuda"))
async def start(message: Message) -> None:
    uid = message.from_user.id
    if not allowed(uid):
        await message.answer(f"Finora es privado por ahora 🔒\nTu id de Telegram es <code>{uid}</code>.")
        return
    async with session() as s, s.begin():
        await repository.ensure_user(s, uid)
    await message.answer(f"{HELP}\n\nTu id: <code>{uid}</code>")


@router.message(Command("medios"))
async def list_methods(message: Message) -> None:
    if not allowed(message.from_user.id):
        return
    async with session() as s, s.begin():
        await repository.ensure_user(s, message.from_user.id)
        methods = await repository.payment_methods(s, message.from_user.id)
    lines = [
        f"• {escape(m.name)} ({m.default_currency})" + (f" · tarjeta ****{m.card_last4}" if m.card_last4 else "")
        for m in methods
    ]
    await message.answer(
        "<b>Tus medios de pago</b>\n" + "\n".join(lines) + "\n\nAñade o edita uno: /medio Nombre MONEDA [últimos 4]"
    )


@router.message(Command("medio"))
async def add_method(message: Message, command: CommandObject) -> None:
    if not allowed(message.from_user.id):
        return
    parts = (command.args or "").split()
    # Los últimos 4 dígitos son opcionales: sirven para reconocer la tarjeta en una boleta ("CB ****4821").
    last4 = parts.pop() if parts and len(parts[-1]) == 4 and parts[-1].isdigit() else None
    if len(parts) < 2 or parts[-1].upper() not in {"EUR", "PEN", "USD"}:
        await message.answer(
            "Uso: <code>/medio Nombre MONEDA [últimos 4 dígitos]</code>\n"
            "p. ej. <code>/medio Revolut EUR</code> o <code>/medio N26 EUR 4821</code>"
        )
        return
    name, currency = " ".join(parts[:-1])[:50], parts[-1].upper()
    uid = message.from_user.id
    async with session() as s, s.begin():
        await repository.ensure_user(s, uid)
        # "/medio n26 …" edita "N26" en vez de crear un duplicado con otras mayúsculas.
        existing = [m.name for m in await repository.payment_methods(s, uid)]
        name = next((n for n in existing if normalize(n) == normalize(name)), name)
        await repository.save_payment_method(s, uid, name, currency, last4)
    extra = f" · tarjeta ****{last4}" if last4 else ""
    await message.answer(f"✅ Medio de pago <b>{escape(name)}</b> ({currency}){extra} listo.")


@router.message(Command("deshacer"))
async def undo(message: Message) -> None:
    if not allowed(message.from_user.id):
        return
    async with session() as s, s.begin():
        deleted = await repository.delete_last(s, message.from_user.id)
    if not deleted:
        await message.answer("No hay nada que deshacer.")
        return
    sheets_sync.schedule(message.from_user.id)
    lines = [f"• {escape(t.description)} · {money(t.amount, t.currency)} · {t.date:%d/%m}" for t in deleted[:10]]
    if len(deleted) > 10:
        lines.append(f"… y {len(deleted) - 10} más (era un lote de un PDF)")
    await message.answer(f"🗑 Borré {len(deleted)}:\n" + "\n".join(lines))


@router.message(Command("conectar"))
async def connect_sheet(message: Message, command: CommandObject) -> None:
    """/conectar <link del Sheet>: el bot arma las pestañas y escribe todos mis movimientos."""
    if not allowed(message.from_user.id):
        return
    account = sheets.service_account(get_settings())
    if not account:
        await message.answer("😵 El bot no tiene configurada la cuenta de Google.")
        return
    email = account["client_email"]  # con este correo hay que compartir el Sheet
    sheet_id = sheets.sheet_id_from(command.args or "")
    if not sheet_id:
        await message.answer(
            "📊 <b>Conectar tu Google Sheet</b>\n"
            "1. Crea un Google Sheet vacío (sheets.new).\n"
            f"2. Compártelo como <b>Editor</b> con:\n<code>{email}</code>\n"
            "3. Mándame <code>/conectar</code> + el link del Sheet.\n\n"
            "Yo armo las pestañas (Movimientos, Resumen, Por medio de pago, Config) y lo mantengo al día."
        )
        return
    uid = message.from_user.id
    await message.bot.send_chat_action(message.chat.id, "typing")
    try:
        count = await sheets_sync.sync_user(uid, sheet_id, setup=True)
    except sheets.SheetAccessError:
        await message.answer(
            f"🔒 No puedo abrir ese Sheet. Compártelo como <b>Editor</b> con\n<code>{email}</code>\ny reintenta."
        )
        return
    except Exception:
        log.exception("No pude preparar el Sheet")
        await message.answer("😵 Abrí el Sheet pero no pude escribir en él. ¿Lo compartiste como Editor?")
        return
    async with session() as s, s.begin():
        await repository.set_sheet(s, uid, sheet_id)
    await message.answer(
        f"✅ Sheet conectado: escribí <b>{count}</b> movimientos.\n"
        "Desde ahora se actualiza solo unos segundos después de cada cambio. Para forzarlo: /sincronizar"
    )


@router.message(Command("sincronizar"))
async def resync_sheet(message: Message) -> None:
    if not allowed(message.from_user.id):
        return
    await message.bot.send_chat_action(message.chat.id, "typing")
    try:
        count = await sheets_sync.sync_user(message.from_user.id, setup=True)
    except Exception:
        log.exception("No pude sincronizar el Sheet")
        await message.answer(
            "😵 No pude escribir en tu Sheet. ¿Sigue compartido como Editor? Reconéctalo con /conectar"
        )
        return
    if count is None:
        await message.answer("Todavía no conectaste un Sheet. Mira cómo con /conectar")
        return
    await message.answer(f"✅ Sheet al día: {count} movimientos.")


@router.message(Command("resumen"))
async def summary(message: Message) -> None:
    if not allowed(message.from_user.id):
        return
    today = repository.today(get_settings().timezone)
    async with session() as s:
        rows = await repository.month_summary(s, message.from_user.id, today.year, today.month)
    spent = [(n, c, a) for n, c, a, transfer in rows if not transfer and a < 0]
    if not spent:
        await message.answer(f"Sin gastos registrados en {today:%m/%Y} todavía.")
        return
    totals: dict[str, Decimal] = {}
    for _, cur, amount in spent:
        totals[cur] = totals.get(cur, Decimal(0)) + amount
    lines = [f"• {escape(name)}: {money(amount, cur)}" for name, cur, amount in spent]
    total_line = " · ".join(money(v, k) for k, v in totals.items())
    await message.answer(
        f"<b>Gastos de {today:%m/%Y}</b> (sin transferencias)\n" + "\n".join(lines) + f"\n\n<b>Total:</b> {total_line}"
    )


# ── Mensajes: texto, audio y fotos ─────────────────────────────────────────────────────


async def _context(uid: int):
    """Lo que hace falta para interpretar un mensaje: mis medios, categorías e historial."""
    async with session() as s, s.begin():
        await repository.ensure_user(s, uid)
        methods = await repository.payment_methods(s, uid)
        cats = await repository.categories(s, uid)
        history = await repository.category_history(s, uid)
    return methods, cats, history


async def _reject(message: Message) -> bool:
    if allowed(message.from_user.id):
        return False
    await message.answer(f"Finora es privado por ahora 🔒 (tu id: <code>{message.from_user.id}</code>)")
    return True


LLM_DOWN = (
    "😵 No pude interpretarlo (la IA no responde o se acabó la cuota del día).\n"
    "Prueba con el formato simple: <code>lidl 14.60 n26</code>"
)


@router.message(F.text & ~F.text.startswith("/"))
async def on_text(message: Message) -> None:
    if await _reject(message):
        return
    await _handle_text(message, message.text, source="text")


@router.message(F.voice | F.audio)
async def on_voice(message: Message) -> None:
    """Nota de voz → Whisper → el mismo camino que un texto escrito."""
    if await _reject(message):
        return
    media = message.voice or message.audio
    if (media.duration or 0) > MAX_AUDIO_SECONDS:
        await message.answer(f"🎙 El audio es muy largo (máx. {MAX_AUDIO_SECONDS} s). Díctame solo el gasto.")
        return
    await message.bot.send_chat_action(message.chat.id, "typing")
    audio = await message.bot.download(media.file_id)  # en memoria: el audio no se guarda en disco
    filename = getattr(media, "file_name", None) or "voice.ogg"
    try:
        text = await transcribe(audio.read(), filename, get_settings())
    except LLMUnavailable:
        await message.answer("😵 No pude transcribir el audio ahora. Escríbemelo, porfa.")
        return
    if not text:
        await message.answer("🎙 No entendí nada en el audio.")
        return
    await message.answer(f"🎙 <i>«{escape(text)}»</i>")  # para ver qué entendió Whisper
    await _handle_text(message, text, source="audio")


async def _handle_text(message: Message, text: str, source: str) -> None:
    uid = message.from_user.id
    settings = get_settings()
    today = repository.today(settings.timezone)
    methods, cats, history = await _context(uid)
    method_currency = {m.name: m.default_currency for m in methods}

    draft = quick_parse(text, method_currency, today, settings.default_currency)
    if draft:
        draft.source = source
        drafts = [draft]
    else:
        await message.bot.send_chat_action(message.chat.id, "typing")
        try:
            drafts = await extract(text, method_currency, [c.name for c in cats], today, settings, source=source)
        except LLMUnavailable:
            await message.answer(LLM_DOWN)
            return
    if not drafts:
        await message.answer("No encontré ningún gasto en tu mensaje. Ejemplo: <code>lidl 14.60 n26</code>")
        return
    await _send_drafts(message, uid, drafts, cats, history)


@router.message(F.photo | (F.document & F.document.mime_type.startswith("image/")))
async def on_photo(message: Message) -> None:
    """Foto de una boleta o captura de la app del banco → modelo con visión."""
    if await _reject(message):
        return
    if message.photo:
        file_id, mime = message.photo[-1].file_id, "image/jpeg"  # la última es la de mayor resolución
    else:
        if (message.document.file_size or 0) > MAX_IMAGE_BYTES:
            await message.answer("📷 La imagen pesa demasiado (máx. 10 MB).")
            return
        file_id, mime = message.document.file_id, message.document.mime_type
    image = (await message.bot.download(file_id)).read()  # solo en memoria; nunca se guarda
    file_hash = hashlib.sha256(image).hexdigest()  # la huella sí: para detectar reenvíos
    uid = message.from_user.id
    async with session() as s:
        already = await repository.file_import_info(s, uid, file_hash)
    if already:
        # Antes de gastar cuota de visión: esta misma foto ya pasó por el bot.
        resend_id = await resent.add(uid, (file_id, mime, message.caption or "", file_hash))
        count, when = already
        await message.answer(
            f"📷 Esta misma foto ya la registraste el {when:%d/%m} ({count} movimiento{'s' if count > 1 else ''}).",
            reply_markup=yes_no_keyboard(("📷 Leerla igual", f"rr|{resend_id}"), ("❌ No", f"rx|{resend_id}")),
        )
        return
    await _read_photo(message, uid, image, mime, message.caption or "", file_hash)


async def _read_photo(message: Message, uid: int, image: bytes, mime: str, caption: str, file_hash: str) -> None:
    """`message` es el chat donde responder (en un botón, el mensaje del bot: por eso `uid` va aparte)."""
    await message.bot.send_chat_action(message.chat.id, "typing")
    settings = get_settings()
    today = repository.today(settings.timezone)
    methods, cats, history = await _context(uid)
    method_currency = {m.name: m.default_currency for m in methods}
    cards = {m.card_last4: m.name for m in methods if m.card_last4}
    try:
        async with vision_lock:
            drafts = await extract_image(
                image,
                mime,
                caption,
                method_currency,
                cards,
                [c.name for c in cats],
                today,
                settings,
                file_hash=file_hash,
            )
    except LLMUnavailable:
        await message.answer("😵 No pude leer la imagen ahora (la IA no responde). Escríbeme el gasto, porfa.")
        return
    if not drafts:
        await message.answer(
            "📷 No encontré una boleta ni movimientos en la imagen.\n"
            "Si es un estado de cuenta, mándame el <b>PDF</b>: lo leo completo y compruebo los saldos."
        )
        return
    # Primero confirmo el medio de pago de TODA la foto (un toque); después, la categoría de cada movimiento.
    batch_id = await photos.add(uid, PhotoBatch(drafts))
    await message.answer(photo_summary(drafts), reply_markup=photo_confirm_keyboard(batch_id, drafts))


async def _send_drafts(message: Message, user_id: int, drafts: list[Draft], cats: list[Category], history) -> None:
    """Una tarjeta con botones de categoría por cada borrador. `message` es el chat donde se responde."""
    suggester = CategorySuggester(history)
    for d in drafts:
        pending_id = await pending.add(user_id, d)
        text, markup = _card_text(d), _category_markup(pending_id, d, cats, suggester)
        try:
            await message.answer(text, reply_markup=markup)
        except TelegramRetryAfter as e:  # un PDF puede dejar decenas de tarjetas: Telegram pide esperar
            await asyncio.sleep(e.retry_after)
            await message.answer(text, reply_markup=markup)


def _card_text(draft: Draft) -> str:
    return card(draft) + "\n\n¿Categoría?"


def _category_markup(pending_id: str, draft: Draft, cats: list[Category], suggester: CategorySuggester):
    """Botones de categoría, con la ⭐ primero.

    - Una transferencia (2 patas) solo puede ir a categorías de transferencia.
    - Un movimiento suelto ve primero las normales y al final las de transferencia: así un
      "PAGO BANCA MOVIL" en la tarjeta (una sola pata) puede ir a "Credit card payments".
    """
    if draft.kind == "transfer":
        main, extra = [c for c in cats if c.is_transfer], []
    else:
        main, extra = [c for c in cats if not c.is_transfer], [c for c in cats if c.is_transfer]
    by_id = {c.id: c for c in main + extra}
    by_name = {c.name: c.id for c in main + extra}
    guess = by_name.get(draft.category_guess or "")
    # Un movimiento de PDF ya trae su ⭐ decidida (reglas del banco > historial); el resto, como siempre.
    starred = guess if draft.source == "pdf" and guess else suggester.suggest(draft.description) or guess
    starred = starred if starred in by_id else None
    main_ids = suggester.order([c.id for c in main], starred if starred in {c.id for c in main} else None)
    extra_ids = [c.id for c in extra if c.id != starred]
    if starred is not None and starred not in main_ids:
        main_ids = [starred, *main_ids]  # la ⭐ es de transferencia: va primero igual
    return category_keyboard(pending_id, [by_id[i] for i in main_ids + extra_ids], starred)


# ── Botones ──────────────────────────────────────────────────────────────────────────────


async def _get(callback: CallbackQuery, pending_id: str):
    item = await pending.get(pending_id, callback.from_user.id)
    if item is None:
        await callback.answer("Este borrador expiró. Vuelve a mandar el mensaje.", show_alert=True)
        await callback.message.edit_reply_markup(reply_markup=None)
    return item


@router.callback_query(F.data.startswith("c|"))
async def on_category(callback: CallbackQuery) -> None:
    _, pending_id, category_id, *force = callback.data.split("|")  # "…|f" = guardar aunque parezca repetido
    item = await _get(callback, pending_id)
    if item is None:
        return
    draft, uid = item.value, callback.from_user.id
    if force:
        draft.duplicate_checked = True
    async with session() as s, s.begin():
        cat = await s.get(Category, int(category_id))
        if cat is None or cat.user_id != uid:
            await callback.answer("Categoría no válida", show_alert=True)
            return
        methods = {m.name: m for m in await repository.payment_methods(s, uid)}
        if not draft.duplicate_checked and draft.kind != "transfer":
            method = methods.get(draft.payment_method or "")
            dup = await repository.find_duplicate(
                s, uid, draft.date, draft.signed_amount, draft.currency, method.id if method else None
            )
            if dup is not None:
                names = {m.id: m.name for m in methods.values()}
                await callback.message.edit_text(
                    duplicate_warning(draft, dup, names.get(dup.payment_method_id)),
                    reply_markup=duplicate_warning_keyboard(pending_id, cat.id),
                )
                await callback.answer()
                return
        s.add_all(_to_transactions(draft, uid, cat.id, methods))
    sheets_sync.schedule(uid)
    await pending.pop(pending_id)
    await callback.message.edit_text(f"{card(item.value)}\n\n✅ Guardado · <b>{escape(cat.name)}</b>")
    await callback.answer("Guardado")


def _to_transactions(draft: Draft, user_id: int, category_id: int, methods: dict[str, PaymentMethod]):
    """Borrador → filas de `transactions`. Una transferencia son 2 filas con el mismo transfer_id."""

    def row(amount: Decimal, method_name: str | None, transfer_id: uuid.UUID | None = None) -> Transaction:
        method = methods.get(method_name) if method_name else None
        closing: dt.date | None = None
        if method and method.statement_day:
            closing = statement_date(draft.date, method.statement_day)
        return Transaction(
            user_id=user_id,
            description=draft.description,
            raw_description=draft.raw_text,
            amount=amount,
            currency=draft.currency,
            date=draft.date,
            category_id=category_id,
            payment_method_id=method.id if method else None,
            statement_date=closing,
            transfer_id=transfer_id,
            source=draft.source,
            file_hash=draft.file_hash,
        )

    if draft.kind == "transfer":
        tid = uuid.uuid4()
        return [row(-draft.amount, draft.payment_method, tid), row(draft.amount, draft.to_payment_method, tid)]
    return [row(draft.signed_amount, draft.payment_method)]


@router.callback_query(F.data.startswith("p|"))
async def on_choose_method(callback: CallbackQuery) -> None:
    _, pending_id = callback.data.split("|")
    if await _get(callback, pending_id) is None:
        return
    async with session() as s:
        methods = await repository.payment_methods(s, callback.from_user.id)
    await callback.message.edit_reply_markup(reply_markup=method_keyboard(pending_id, methods))
    await callback.answer()


@router.callback_query(F.data.startswith("m|"))
async def on_method(callback: CallbackQuery) -> None:
    _, pending_id, method_id = callback.data.split("|")
    item = await _get(callback, pending_id)
    if item is None:
        return
    async with session() as s:
        method = await s.get(PaymentMethod, int(method_id)) if method_id != "0" else None
        if method is not None and method.user_id != callback.from_user.id:
            return
        item.value.payment_method = method.name if method else None
        if method and not item.value.currency_explicit:
            item.value.currency = method.default_currency  # "lidl 14.60" + BCP → soles
        cats = await repository.categories(s, callback.from_user.id)
        history = await repository.category_history(s, callback.from_user.id)
    await pending.save(pending_id, item.value)
    markup = _category_markup(pending_id, item.value, cats, CategorySuggester(history))
    await callback.message.edit_text(_card_text(item.value), reply_markup=markup)
    await callback.answer()


@router.callback_query(F.data.startswith("b|"))
async def on_back(callback: CallbackQuery) -> None:
    _, pending_id = callback.data.split("|")
    item = await _get(callback, pending_id)
    if item is None:
        return
    async with session() as s:
        cats = await repository.categories(s, callback.from_user.id)
        history = await repository.category_history(s, callback.from_user.id)
    markup = _category_markup(pending_id, item.value, cats, CategorySuggester(history))
    await callback.message.edit_reply_markup(reply_markup=markup)
    await callback.answer()


# ── Botones de la confirmación de una foto ───────────────────────────────────────────────


async def _get_batch(callback: CallbackQuery, batch_id: str) -> PhotoBatch | None:
    item = await photos.get(batch_id, callback.from_user.id)
    if item is None:
        await callback.answer("Esta foto expiró. Vuelve a mandarla.", show_alert=True)
        await callback.message.edit_reply_markup(reply_markup=None)
        return None
    return item.value


async def _release_batch(callback: CallbackQuery, batch_id: str, batch: PhotoBatch) -> None:
    """Medio confirmado: cierro la pregunta de la foto y mando la tarjeta de cada movimiento."""
    await photos.pop(batch_id)
    await callback.message.edit_text(photo_summary(batch.drafts, PHOTO_CONFIRMED))
    _, cats, history = await _context(callback.from_user.id)
    await _send_drafts(callback.message, callback.from_user.id, batch.drafts, cats, history)
    await callback.answer()


@router.callback_query(F.data.startswith("fo|"))
async def on_photo_ok(callback: CallbackQuery) -> None:
    _, batch_id = callback.data.split("|")
    if batch := await _get_batch(callback, batch_id):
        await _release_batch(callback, batch_id, batch)


@router.callback_query(F.data.startswith("fp|"))
async def on_photo_pick(callback: CallbackQuery) -> None:
    _, batch_id = callback.data.split("|")
    if await _get_batch(callback, batch_id) is None:
        return
    async with session() as s:
        methods = await repository.payment_methods(s, callback.from_user.id)
    await callback.message.edit_reply_markup(reply_markup=method_keyboard(batch_id, methods, prefix="fm", back="fb"))
    await callback.answer()


@router.callback_query(F.data.startswith("fm|"))
async def on_photo_method(callback: CallbackQuery) -> None:
    """Elegí otro medio para la foto: se aplica a todos sus movimientos."""
    _, batch_id, method_id = callback.data.split("|")
    batch = await _get_batch(callback, batch_id)
    if batch is None:
        return
    async with session() as s:
        method = await s.get(PaymentMethod, int(method_id)) if method_id != "0" else None
    if method is not None and method.user_id != callback.from_user.id:
        return
    for d in batch.drafts:
        if d.kind == "transfer":
            continue
        d.payment_method = method.name if method else None
        d.method_hint = "lo elegiste tú" if method else None
        if method and not d.currency_explicit:
            d.currency = method.default_currency
    await _release_batch(callback, batch_id, batch)


@router.callback_query(F.data.startswith("fb|"))
async def on_photo_back(callback: CallbackQuery) -> None:
    _, batch_id = callback.data.split("|")
    if batch := await _get_batch(callback, batch_id):
        await callback.message.edit_reply_markup(reply_markup=photo_confirm_keyboard(batch_id, batch.drafts))
        await callback.answer()


@router.callback_query(F.data.startswith("fx|"))
async def on_photo_discard(callback: CallbackQuery) -> None:
    _, batch_id = callback.data.split("|")
    if batch := await _get_batch(callback, batch_id):
        await photos.pop(batch_id)
        await callback.message.edit_text(f"<s>{photo_summary(batch.drafts, tail='')}</s>\n\n❌ Foto descartada")
        await callback.answer()


@router.callback_query(F.data.startswith("x|"))
async def on_discard(callback: CallbackQuery) -> None:
    _, pending_id = callback.data.split("|")
    item = await _get(callback, pending_id)
    if item is None:
        return
    await pending.pop(pending_id)
    await callback.message.edit_text(f"<s>{card(item.value)}</s>\n\n❌ Descartado")
    await callback.answer()


# ── Foto reenviada ───────────────────────────────────────────────────────────────────────


@router.callback_query(F.data.startswith("rr|") | F.data.startswith("rx|"))
async def on_resent_photo(callback: CallbackQuery) -> None:
    action, resend_id = callback.data.split("|")
    item = await resent.get(resend_id, callback.from_user.id)
    await resent.pop(resend_id)
    if item is None:
        await callback.answer("Expiró. Vuelve a mandar la foto.", show_alert=True)
        await callback.message.edit_reply_markup(reply_markup=None)
        return
    await callback.answer()
    if action == "rx":
        await callback.message.edit_text(callback.message.html_text + "\n\n👍 No la leo.")
        return
    await callback.message.edit_reply_markup(reply_markup=None)
    file_id, mime, caption, file_hash = item.value
    image = (await callback.bot.download(file_id)).read()  # Telegram guarda la foto: se vuelve a bajar
    await _read_photo(callback.message, callback.from_user.id, image, mime, caption, file_hash)


# ── Estados de cuenta en PDF ──────────────────────────────────────────────────────────────


@router.message(F.document & (F.document.mime_type == "application/pdf"))
async def on_pdf(message: Message) -> None:
    """PDF del banco → se lee con código (sin IA), se verifica contra los saldos y se revisa por etapas."""
    if await _reject(message):
        return
    if (message.document.file_size or 0) > MAX_PDF_BYTES:
        await message.answer("📄 El PDF pesa demasiado (máx. 10 MB).")
        return
    await message.bot.send_chat_action(message.chat.id, "typing")
    pdf = (await message.bot.download(message.document.file_id)).read()  # en memoria; nunca se guarda
    file_hash = hashlib.sha256(pdf).hexdigest()
    try:
        statement = read_statement(pdf)
    except UnknownStatement as e:
        await message.answer(f"📄 {escape(str(e))}")
        return
    except Exception:
        log.exception("No pude leer el PDF")
        await message.answer("📄 Reconocí el banco, pero no pude leer el PDF (¿cambió el formato?). No guardé nada.")
        return
    if not statement.lines:
        await message.answer(f"📄 {escape(statement.bank)}: no encontré movimientos en este PDF.")
        return
    if not statement.ok:
        bad = [p for p in statement.periods if not p.ok]
        lines = [
            f"• {p.start:%d/%m}–{p.end:%d/%m}: {money(p.opening, p.currency or statement.currency)} + "
            f"{money(p.total, p.currency or statement.currency)} ≠ {money(p.closing, p.currency or statement.currency)}"
            for p in bad
        ]
        await message.answer(
            f"❌ <b>{escape(statement.bank)}</b>: lo que leí no cuadra con los saldos del banco en "
            f"{len(bad)} periodo(s), así que no guardo nada:\n" + "\n".join(lines)
        )
        return

    uid = message.from_user.id
    async with session() as s, s.begin():
        await repository.ensure_user(s, uid)
        methods = {m.name: m for m in await repository.payment_methods(s, uid)}
        method = methods.get(statement.bank) or await repository.save_payment_method(
            s, uid, statement.bank, statement.currency
        )
        cats = await repository.categories(s, uid)
        history = await repository.category_history(s, uid)
        existing = await repository.transactions_between(s, uid, *lookup_window(statement))
        already = await repository.file_import_info(s, uid, file_hash)
    classifier = Classifier(cats, CategorySuggester(history), get_settings().own_name_list)
    plan = plan_import(statement, method, existing, classifier, file_hash)
    plan.already = already
    import_id = await imports.add(uid, plan)
    await _show_stage(message, uid, import_id, plan, edit=False)


NEXT_STAGE = {"report": "dups", "dups": "groups", "groups": "starred", "starred": "done"}


def _has_work(plan: StatementImport) -> bool:
    return {
        "report": True,
        "dups": bool(plan.duplicates),
        "groups": bool(plan.groups),
        "starred": bool(plan.starred),
    }.get(plan.stage, False)


def _advance(plan: StatementImport) -> None:
    plan.stage = NEXT_STAGE.get(plan.stage, "done")
    plan.page, plan.index, plan.one_by_one = 0, 0, False


async def _show_stage(message: Message, uid: int, import_id: str, plan: StatementImport, edit: bool) -> None:
    """Muestra la pregunta de la etapa en curso (editando el mensaje o en uno nuevo) o termina.

    Etapas: report (informe, no guarda nada) → dups (✅) → groups (🧺) → starred (⭐) → done (❓ tarjetas).
    Las etapas sin nada que preguntar se saltan solas.
    """
    while plan.stage != "done" and not _has_work(plan):
        _advance(plan)
    if plan.stage == "report":
        text, pages = report_text(plan)
        markup = report_keyboard(import_id, plan, pages)
        if markup is None:
            await imports.pop(import_id)  # todo cuadra y no hay nada que importar: fin
    elif plan.stage == "dups" and plan.one_by_one:
        async with session() as s:
            names = {m.id: m.name for m in await repository.payment_methods(s, uid)}
        text, markup = duplicate_card(plan, names), duplicate_card_keyboard(import_id)
    elif plan.stage == "dups":
        text, pages = duplicates_text(plan)
        markup = duplicates_keyboard(import_id, min(plan.page, pages - 1), pages)
    elif plan.stage == "groups" and plan.one_by_one:
        text, markup = group_card(plan), group_card_keyboard(import_id)
    elif plan.stage == "groups":
        text, pages = groups_text(plan)
        markup = groups_keyboard(import_id, min(plan.page, pages - 1), pages)
    elif plan.stage == "starred":
        text, pages = starred_text(plan)
        markup = starred_keyboard(import_id, min(plan.page, pages - 1), pages, len(plan.starred))
    else:
        await _finish_import(message, uid, import_id, plan)
        return
    if markup is not None:
        await imports.save(import_id, plan)  # todos los botones de un PDF pasan por aquí: se guarda el avance
    if edit:
        await message.edit_text(text, reply_markup=markup)
    else:
        await message.answer(text, reply_markup=markup)


async def _next_stage(callback: CallbackQuery, import_id: str, plan: StatementImport, closing: str | None) -> None:
    """Cierra la pregunta actual (con `closing`, o solo quitando los botones) y pasa a la siguiente etapa."""
    if closing is None:
        await callback.message.edit_reply_markup(reply_markup=None)
    else:
        await callback.message.edit_text(closing)
    _advance(plan)
    await _show_stage(callback.message, callback.from_user.id, import_id, plan, edit=False)


async def _finish_import(message: Message, uid: int, import_id: str, plan: StatementImport) -> None:
    await imports.pop(import_id)
    parts = [f"✅ <b>{escape(plan.statement.bank)}</b>: guardé {plan.saved}"]
    if plan.skipped:
        parts.append(f"{plan.skipped} ya estaban anotados")
    if plan.unsure:
        parts.append(f"faltan {len(plan.unsure)}: elige su categoría 👇")
    await message.answer(" · ".join(parts))
    if plan.unsure:
        _, cats, history = await _context(uid)
        await _send_drafts(message, uid, plan.unsure, cats, history)


async def _get_import(callback: CallbackQuery, import_id: str) -> StatementImport | None:
    item = await imports.get(import_id, callback.from_user.id)
    if item is None:
        await callback.answer("Esta importación expiró o ya terminó. Vuelve a mandar el PDF.", show_alert=True)
        await callback.message.edit_reply_markup(reply_markup=None)
        return None
    return item.value


async def _classifier(uid: int) -> Classifier:
    _, cats, history = await _context(uid)
    return Classifier(cats, CategorySuggester(history), get_settings().own_name_list)


@router.callback_query(F.data.startswith("sp|"))
async def on_import_page(callback: CallbackQuery) -> None:
    _, import_id, page = callback.data.split("|")
    if plan := await _get_import(callback, import_id):
        plan.page = int(page)
        await _show_stage(callback.message, callback.from_user.id, import_id, plan, edit=True)
        await callback.answer()


@router.callback_query(F.data.startswith("si|"))
async def on_import_report(callback: CallbackQuery) -> None:
    """Después del informe: importar lo que falta, o quedarse solo con la verificación."""
    _, import_id, action = callback.data.split("|")
    plan = await _get_import(callback, import_id)
    if plan is None or plan.stage != "report":
        return
    await callback.answer()
    if action == "no":
        await imports.pop(import_id)
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.answer("👍 Solo verificación: no guardé nada.")
        return
    await _next_stage(callback, import_id, plan, closing=None)  # el informe queda como registro


@router.callback_query(F.data.startswith("sd|"))
async def on_import_duplicates(callback: CallbackQuery) -> None:
    """Lista de repetidos: o son todos los mismos, o los reviso uno por uno."""
    _, import_id, action = callback.data.split("|")
    plan = await _get_import(callback, import_id)
    if plan is None or plan.stage != "dups":
        return
    await callback.answer()
    if action == "all":
        plan.skipped += len(plan.duplicates)
        await _next_stage(callback, import_id, plan, f"🔁 {len(plan.duplicates)} ya estaban anotados: no los importo.")
    else:
        plan.one_by_one, plan.index = True, 0
        await _show_stage(callback.message, callback.from_user.id, import_id, plan, edit=True)


@router.callback_query(F.data.startswith("sw|"))
async def on_import_duplicate_one(callback: CallbackQuery) -> None:
    """Uno por uno: "es el mismo" (no se importa) o "es otro" (pasa a elegir categoría)."""
    _, import_id, action = callback.data.split("|")
    plan = await _get_import(callback, import_id)
    if plan is None or plan.stage != "dups" or not plan.one_by_one or plan.index >= len(plan.duplicates):
        return
    await callback.answer()
    uid, total = callback.from_user.id, len(plan.duplicates)
    if action == "same":
        plan.skipped += 1
        plan.index += 1
    elif action == "other":
        draft = plan.duplicates[plan.index][0]
        draft.duplicate_checked = True
        (await _classifier(uid)).place(draft, plan)
        plan.index += 1
    else:  # "rest"
        plan.skipped += total - plan.index
        plan.index = total
    if plan.index < total:
        await _show_stage(callback.message, uid, import_id, plan, edit=True)
        return
    pending_ids = {id(d) for d in plan.unsure} | {id(d) for d, _ in plan.starred}  # por identidad, no por ==
    others = sum(1 for d, _ in plan.duplicates if id(d) in pending_ids)
    closing = f"🔁 Repetidos revisados: {total - others} ya estaban" + (f", {others} son nuevos." if others else ".")
    await _next_stage(callback, import_id, plan, closing)


@router.callback_query(F.data.startswith("sg|"))
async def on_import_groups(callback: CallbackQuery) -> None:
    """Lista de grupos (varios cargos = un registro mío): o son todos correctos, o uno por uno."""
    _, import_id, action = callback.data.split("|")
    plan = await _get_import(callback, import_id)
    if plan is None or plan.stage != "groups":
        return
    await callback.answer()
    if action == "all":
        charges = sum(len(ds) for _, ds in plan.groups)
        plan.skipped += charges
        await _next_stage(callback, import_id, plan, f"🧺 {charges} cargos ya estaban en tus registros agrupados.")
    else:
        plan.one_by_one, plan.index = True, 0
        await _show_stage(callback.message, callback.from_user.id, import_id, plan, edit=True)


@router.callback_query(F.data.startswith("sh|"))
async def on_import_group_one(callback: CallbackQuery) -> None:
    """Un grupo: "sí, es mi registro" (sus cargos no se importan) o "no, son otros" (pasan a importarse)."""
    _, import_id, action = callback.data.split("|")
    plan = await _get_import(callback, import_id)
    if plan is None or plan.stage != "groups" or not plan.one_by_one or plan.index >= len(plan.groups):
        return
    await callback.answer()
    uid, total = callback.from_user.id, len(plan.groups)
    if action == "same":
        plan.skipped += len(plan.groups[plan.index][1])
        plan.index += 1
    elif action == "other":
        classifier = await _classifier(uid)
        for draft in plan.groups[plan.index][1]:
            classifier.place(draft, plan)
        plan.index += 1
    else:  # "rest"
        plan.skipped += sum(len(ds) for _, ds in plan.groups[plan.index :])
        plan.index = total
    if plan.index < total:
        await _show_stage(callback.message, uid, import_id, plan, edit=True)
        return
    await _next_stage(callback, import_id, plan, f"🧺 Grupos revisados ({total}).")


@router.callback_query(F.data.startswith("ss|"))
async def on_import_starred(callback: CallbackQuery) -> None:
    """Los nuevos con ⭐: se guardan todos juntos, o pasan a tarjetas individuales."""
    _, import_id, action = callback.data.split("|")
    plan = await _get_import(callback, import_id)
    if plan is None or plan.stage != "starred":
        return
    await callback.answer()
    uid = callback.from_user.id
    if action == "save":
        async with session() as s, s.begin():  # una sola transacción: /deshacer borra el lote entero
            methods = {m.name: m for m in await repository.payment_methods(s, uid)}
            for draft, category_id in plan.starred:
                s.add_all(_to_transactions(draft, uid, category_id, methods))
        sheets_sync.schedule(uid)
        plan.saved += len(plan.starred)
        closing = f"⭐ Guardé {len(plan.starred)} con su ⭐. (/deshacer los borra todos juntos)"
    else:
        plan.unsure = [d for d, _ in plan.starred] + plan.unsure  # con su ⭐ marcada en la tarjeta
        closing = f"⭐ Los {len(plan.starred)} con ⭐ van uno por uno, abajo."
    plan.starred = []
    await _next_stage(callback, import_id, plan, closing)


@router.callback_query(F.data.startswith("sx|"))
async def on_import_cancel(callback: CallbackQuery) -> None:
    _, import_id = callback.data.split("|")
    if plan := await _get_import(callback, import_id):
        await imports.pop(import_id)
        extra = f" Ya había guardado {plan.saved}: /deshacer los borra." if plan.saved else " No guardé nada."
        await callback.message.edit_text(f"❌ Importación de {escape(plan.statement.bank)} cancelada.{extra}")
        await callback.answer()
