"""What the bot does with each message and each button.

Path of a message:
    voice ──▶ llm.transcribe (Whisper) ──┐
    text  ───────────────────────────────┴▶ quick_parse (no LLM) ─▶ understood? ──no──▶ llm.extract
    photo ──▶ llm.extract_image (vision) ─────────────────────────────────┐                  │
                                                                          └────────┬─────────┘
                                                                                   ▼
                                  one draft per transaction + ⭐ (CategorySuggester)
                                                         ▼
                                  card with category buttons
                                                         ▼
                        I tap a category ──▶ looks like a saved one? ──yes──▶ "Save it anyway?"
                                                         │ no
                                                         ▼
                                  saved to Postgres ──▶ "✅ Saved"

A bank statement PDF takes another path, without AI (see importers/statement.py):
    PDF ──▶ statements.read_statement (adds up?) ──▶ plan_import ──▶ check report (saves nothing)
        └─ only if I tap "Import the missing": 🔁 repeated ─▶ 🧺 groups ─▶ ⭐ in one batch ─▶ ❓ cards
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
    CURRENCY_SYMBOL,
    HELP,
    PHOTO_CONFIRMED,
    card,
    category_keyboard,
    currency_keyboard,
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
# Whatever waits for a tap lives in Postgres (bot/pending.py): it survives the server going to sleep.
pending: PendingStore[Draft] = PendingStore("draft")  # drafts waiting for a category
photos: PendingStore[PhotoBatch] = PendingStore("photo")  # photos waiting for me to confirm the payment method
# Photo already logged: read it anyway? Telegram's file_id is stored (to download it again), not the photo.
resent: PendingStore[tuple[str, str, str, str]] = PendingStore("resent")
imports: PendingStore[StatementImport] = PendingStore("import")  # half-reviewed PDFs

MAX_AUDIO_SECONDS = 120  # saying an expense takes seconds; anything longer is almost certainly not one
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_PDF_BYTES = 10 * 1024 * 1024
# Groq allows ~7,000 image tokens per minute (≈2 photos). With this lock, an album is processed one
# photo at a time instead of all at once, which would hit the limit.
vision_lock = asyncio.Lock()


def allowed(user_id: int) -> bool:
    ids = get_settings().allowed_ids
    return not ids or user_id in ids


def session() -> AsyncSession:
    return async_session_factory()()


# ── Commands ─────────────────────────────────────────────────────────────────────────────


@router.message(CommandStart())
@router.message(Command("help", "ayuda"))  # the Spanish names still work
async def start(message: Message) -> None:
    uid = message.from_user.id
    if not allowed(uid):
        await message.answer(f"Finora is private for now 🔒\nYour Telegram id is <code>{uid}</code>.")
        return
    async with session() as s, s.begin():
        await repository.ensure_user(s, uid)
    await message.answer(f"{HELP}\n\nYour id: <code>{uid}</code>")


@router.message(Command("methods", "medios"))
async def list_methods(message: Message) -> None:
    if not allowed(message.from_user.id):
        return
    async with session() as s, s.begin():
        await repository.ensure_user(s, message.from_user.id)
        methods = await repository.payment_methods(s, message.from_user.id)
    lines = [
        f"• {escape(m.name)} ({m.default_currency})" + (f" · card ****{m.card_last4}" if m.card_last4 else "")
        for m in methods
    ]
    await message.answer(
        "<b>Your payment methods</b>\n" + "\n".join(lines) + "\n\nAdd or edit one: /method Name CURRENCY [last 4]"
    )


@router.message(Command("method", "medio"))
async def add_method(message: Message, command: CommandObject) -> None:
    if not allowed(message.from_user.id):
        return
    parts = (command.args or "").split()
    # The last 4 digits are optional: they help recognize the card on a receipt ("CB ****4821").
    last4 = parts.pop() if parts and len(parts[-1]) == 4 and parts[-1].isdigit() else None
    if len(parts) < 2 or parts[-1].upper() not in {"EUR", "PEN", "USD"}:
        await message.answer(
            "Usage: <code>/method Name CURRENCY [last 4 digits]</code>\n"
            "e.g. <code>/method Revolut EUR</code> or <code>/method N26 EUR 4821</code>"
        )
        return
    name, currency = " ".join(parts[:-1])[:50], parts[-1].upper()
    uid = message.from_user.id
    async with session() as s, s.begin():
        await repository.ensure_user(s, uid)
        # "/method n26 …" edits "N26" instead of creating a duplicate with different capitals.
        existing = [m.name for m in await repository.payment_methods(s, uid)]
        name = next((n for n in existing if normalize(n) == normalize(name)), name)
        await repository.save_payment_method(s, uid, name, currency, last4)
    extra = f" · card ****{last4}" if last4 else ""
    await message.answer(f"✅ Payment method <b>{escape(name)}</b> ({currency}){extra} is ready.")


@router.message(Command("undo", "deshacer"))
async def undo(message: Message) -> None:
    if not allowed(message.from_user.id):
        return
    async with session() as s, s.begin():
        deleted = await repository.delete_last(s, message.from_user.id)
    if not deleted:
        await message.answer("There is nothing to undo.")
        return
    sheets_sync.schedule(message.from_user.id)
    lines = [f"• {escape(t.description)} · {money(t.amount, t.currency)} · {t.date:%d %b}" for t in deleted[:10]]
    if len(deleted) > 10:
        lines.append(f"… and {len(deleted) - 10} more (it was a batch from a PDF)")
    await message.answer(f"🗑 Deleted {len(deleted)}:\n" + "\n".join(lines))


@router.message(Command("connect", "conectar"))
async def connect_sheet(message: Message, command: CommandObject) -> None:
    """/connect <Sheet link>: the bot builds the tabs and writes all my transactions."""
    if not allowed(message.from_user.id):
        return
    account = sheets.service_account(get_settings())
    if not account:
        await message.answer("😵 The bot has no Google account configured.")
        return
    email = account["client_email"]  # the Sheet has to be shared with this address
    sheet_id = sheets.sheet_id_from(command.args or "")
    if not sheet_id:
        await message.answer(
            "📊 <b>Connect your Google Sheet</b>\n"
            "1. Create an empty Google Sheet (sheets.new).\n"
            f"2. Share it as <b>Editor</b> with:\n<code>{email}</code>\n"
            "3. Send me <code>/connect</code> + the Sheet's link.\n\n"
            "I'll build the tabs (Transactions, Summary, By payment method, Config) and keep them up to date."
        )
        return
    uid = message.from_user.id
    await message.bot.send_chat_action(message.chat.id, "typing")
    try:
        count = await sheets_sync.sync_user(uid, sheet_id, setup=True)
    except sheets.SheetAccessError:
        await message.answer(
            f"🔒 I can't open that Sheet. Share it as <b>Editor</b> with\n<code>{email}</code>\nand try again."
        )
        return
    except Exception:
        log.exception("Could not set up the Sheet")
        await message.answer("😵 I opened the Sheet but couldn't write to it. Did you share it as Editor?")
        return
    async with session() as s, s.begin():
        await repository.set_sheet(s, uid, sheet_id)
    await message.answer(
        f"✅ Sheet connected: I wrote <b>{count}</b> transactions.\n"
        "From now on it updates itself a few seconds after each change. To force it: /sync"
    )


@router.message(Command("sync", "sincronizar"))
async def resync_sheet(message: Message) -> None:
    if not allowed(message.from_user.id):
        return
    await message.bot.send_chat_action(message.chat.id, "typing")
    try:
        count = await sheets_sync.sync_user(message.from_user.id, setup=True)
    except Exception:
        log.exception("Could not sync the Sheet")
        await message.answer(
            "😵 I couldn't write to your Sheet. Is it still shared as Editor? Reconnect it with /connect"
        )
        return
    if count is None:
        await message.answer("You haven't connected a Sheet yet. See how with /connect")
        return
    await message.answer(f"✅ Sheet up to date: {count} transactions.")


@router.message(Command("summary", "resumen"))
async def summary(message: Message) -> None:
    if not allowed(message.from_user.id):
        return
    today = repository.today(get_settings().timezone)
    async with session() as s:
        rows = await repository.month_summary(s, message.from_user.id, today.year, today.month)
    spent = [(n, c, a) for n, c, a, transfer in rows if not transfer and a < 0]
    if not spent:
        await message.answer(f"No expenses logged in {today:%B %Y} yet.")
        return
    totals: dict[str, Decimal] = {}
    for _, cur, amount in spent:
        totals[cur] = totals.get(cur, Decimal(0)) + amount
    lines = [f"• {escape(name)}: {money(amount, cur)}" for name, cur, amount in spent]
    total_line = " · ".join(money(v, k) for k, v in totals.items())
    await message.answer(
        f"<b>Spending in {today:%B %Y}</b> (transfers excluded)\n"
        + "\n".join(lines)
        + f"\n\n<b>Total:</b> {total_line}"
    )


# ── Messages: text, voice and photos ─────────────────────────────────────────────────────


async def _context(uid: int):
    """What is needed to interpret a message: my payment methods, categories and history."""
    async with session() as s, s.begin():
        await repository.ensure_user(s, uid)
        methods = await repository.payment_methods(s, uid)
        cats = await repository.categories(s, uid)
        history = await repository.category_history(s, uid)
    return methods, cats, history


async def _reject(message: Message) -> bool:
    if allowed(message.from_user.id):
        return False
    await message.answer(f"Finora is private for now 🔒 (your id: <code>{message.from_user.id}</code>)")
    return True


LLM_DOWN = (
    "😵 I couldn't interpret it (the AI isn't responding or today's quota ran out).\n"
    "Try the simple format: <code>lidl 14.60 n26</code>"
)


@router.message(F.text & ~F.text.startswith("/"))
async def on_text(message: Message) -> None:
    if await _reject(message):
        return
    await _handle_text(message, message.text, source="text")


@router.message(F.voice | F.audio)
async def on_voice(message: Message) -> None:
    """Voice note → Whisper → the same path as a written text."""
    if await _reject(message):
        return
    media = message.voice or message.audio
    if (media.duration or 0) > MAX_AUDIO_SECONDS:
        await message.answer(f"🎙 The audio is too long (max. {MAX_AUDIO_SECONDS} s). Just tell me the expense.")
        return
    await message.bot.send_chat_action(message.chat.id, "typing")
    audio = await message.bot.download(media.file_id)  # in memory: the audio is never written to disk
    filename = getattr(media, "file_name", None) or "voice.ogg"
    try:
        text = await transcribe(audio.read(), filename, get_settings())
    except LLMUnavailable:
        await message.answer("😵 I couldn't transcribe the audio right now. Please type it.")
        return
    if not text:
        await message.answer("🎙 I didn't understand anything in the audio.")
        return
    await message.answer(f"🎙 <i>“{escape(text)}”</i>")  # to see what Whisper understood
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
        await message.answer("I found no expense in your message. Example: <code>lidl 14.60 n26</code>")
        return
    await _send_drafts(message, uid, drafts, cats, history)


@router.message(F.photo | (F.document & F.document.mime_type.startswith("image/")))
async def on_photo(message: Message) -> None:
    """Photo of a receipt or screenshot of the banking app → vision model."""
    if await _reject(message):
        return
    if message.photo:
        file_id, mime = message.photo[-1].file_id, "image/jpeg"  # the last one has the highest resolution
    else:
        if (message.document.file_size or 0) > MAX_IMAGE_BYTES:
            await message.answer("📷 The image is too big (max. 10 MB).")
            return
        file_id, mime = message.document.file_id, message.document.mime_type
    image = (await message.bot.download(file_id)).read()  # in memory only; never stored
    file_hash = hashlib.sha256(image).hexdigest()  # the fingerprint is: to detect photos sent twice
    uid = message.from_user.id
    async with session() as s:
        already = await repository.file_import_info(s, uid, file_hash)
    if already:
        # Before spending vision quota: this very photo already went through the bot.
        resend_id = await resent.add(uid, (file_id, mime, message.caption or "", file_hash))
        count, when = already
        await message.answer(
            f"📷 You already logged this same photo on {when:%d %b} ({count} transaction{'s' if count > 1 else ''}).",
            reply_markup=yes_no_keyboard(("📷 Read it anyway", f"rr|{resend_id}"), ("❌ No", f"rx|{resend_id}")),
        )
        return
    await _read_photo(message, uid, image, mime, message.caption or "", file_hash)


async def _read_photo(message: Message, uid: int, image: bytes, mime: str, caption: str, file_hash: str) -> None:
    """`message` is the chat to answer in (on a button, the bot's own message: that's why `uid` is separate)."""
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
        await message.answer("😵 I couldn't read the image (the AI isn't responding). Please type the expense.")
        return
    if not drafts:
        await message.answer(
            "📷 I found no receipt or transactions in the image.\n"
            "If it's a bank statement, send me the <b>PDF</b>: I read all of it and check the balances."
        )
        return
    # First I confirm the payment method of the WHOLE photo (one tap); then, each transaction's category.
    batch_id = await photos.add(uid, PhotoBatch(drafts))
    await message.answer(photo_summary(drafts), reply_markup=photo_confirm_keyboard(batch_id, drafts))


async def _send_drafts(message: Message, user_id: int, drafts: list[Draft], cats: list[Category], history) -> None:
    """One card with category buttons per draft. `message` is the chat to answer in."""
    suggester = CategorySuggester(history)
    for d in drafts:
        pending_id = await pending.add(user_id, d)
        text, markup = _card_text(d), _category_markup(pending_id, d, cats, suggester)
        try:
            await message.answer(text, reply_markup=markup)
        except TelegramRetryAfter as e:  # a PDF can leave dozens of cards: Telegram asks to wait
            await asyncio.sleep(e.retry_after)
            await message.answer(text, reply_markup=markup)


def _card_text(draft: Draft) -> str:
    return card(draft) + "\n\nCategory?"


def _category_markup(pending_id: str, draft: Draft, cats: list[Category], suggester: CategorySuggester):
    """Category buttons, with the ⭐ first.

    - A transfer (2 legs) can only go to transfer categories.
    - A single transaction shows the normal ones first and the transfer ones last: that way a
      "PAGO BANCA MOVIL" on the card (one leg only) can go to "Credit card payments".
    """
    if draft.kind == "transfer":
        main, extra = [c for c in cats if c.is_transfer], []
    else:
        main, extra = [c for c in cats if not c.is_transfer], [c for c in cats if c.is_transfer]
    by_id = {c.id: c for c in main + extra}
    by_name = {c.name: c.id for c in main + extra}
    guess = by_name.get(draft.category_guess or "")
    # A transaction from a PDF comes with its ⭐ already decided (bank rules > history); the rest, as usual.
    starred = guess if draft.source == "pdf" and guess else suggester.suggest(draft.description) or guess
    starred = starred if starred in by_id else None
    main_ids = suggester.order([c.id for c in main], starred if starred in {c.id for c in main} else None)
    extra_ids = [c.id for c in extra if c.id != starred]
    if starred is not None and starred not in main_ids:
        main_ids = [starred, *main_ids]  # the ⭐ is a transfer category: it still goes first
    return category_keyboard(pending_id, [by_id[i] for i in main_ids + extra_ids], starred)


# ── Buttons ──────────────────────────────────────────────────────────────────────────────


async def _get(callback: CallbackQuery, pending_id: str):
    item = await pending.get(pending_id, callback.from_user.id)
    if item is None:
        await callback.answer("This draft expired. Send the message again.", show_alert=True)
        await callback.message.edit_reply_markup(reply_markup=None)
    return item


@router.callback_query(F.data.startswith("c|"))
async def on_category(callback: CallbackQuery) -> None:
    _, pending_id, category_id, *force = callback.data.split("|")  # "…|f" = save even if it looks repeated
    item = await _get(callback, pending_id)
    if item is None:
        return
    draft, uid = item.value, callback.from_user.id
    if force:
        draft.duplicate_checked = True
    async with session() as s, s.begin():
        cat = await s.get(Category, int(category_id))
        if cat is None or cat.user_id != uid:
            await callback.answer("Invalid category", show_alert=True)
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
    await callback.message.edit_text(f"{card(item.value)}\n\n✅ Saved · <b>{escape(cat.name)}</b>")
    await callback.answer("Saved")


def _to_transactions(draft: Draft, user_id: int, category_id: int, methods: dict[str, PaymentMethod]):
    """Draft → rows of `transactions`. A transfer is 2 rows with the same transfer_id."""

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


# ── Buttons to confirm a photo ───────────────────────────────────────────────────────────


async def _get_batch(callback: CallbackQuery, batch_id: str) -> PhotoBatch | None:
    item = await photos.get(batch_id, callback.from_user.id)
    if item is None:
        await callback.answer("This photo expired. Send it again.", show_alert=True)
        await callback.message.edit_reply_markup(reply_markup=None)
        return None
    return item.value


async def _release_batch(callback: CallbackQuery, batch_id: str, batch: PhotoBatch) -> None:
    """Payment method confirmed: close the photo's question and send one card per transaction."""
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
    """I chose another payment method for the photo: it applies to all its transactions."""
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
        d.method_hint = "you chose it" if method else None
        if method and not d.currency_explicit:
            d.currency = method.default_currency
    await _release_batch(callback, batch_id, batch)


@router.callback_query(F.data.startswith("fc|"))
async def on_photo_pick_currency(callback: CallbackQuery) -> None:
    _, batch_id = callback.data.split("|")
    if await _get_batch(callback, batch_id) is None:
        return
    await callback.message.edit_reply_markup(reply_markup=currency_keyboard(batch_id))
    await callback.answer()


@router.callback_query(F.data.startswith("fu|"))
async def on_photo_currency(callback: CallbackQuery) -> None:
    """I corrected the photo's currency: it applies to all its transactions, and the summary is shown again."""
    _, batch_id, currency = callback.data.split("|")
    batch = await _get_batch(callback, batch_id)
    if batch is None or currency not in CURRENCY_SYMBOL:
        return
    for d in batch.drafts:
        d.currency, d.currency_explicit = currency, True
    await photos.save(batch_id, batch)
    await callback.message.edit_text(
        photo_summary(batch.drafts), reply_markup=photo_confirm_keyboard(batch_id, batch.drafts)
    )
    await callback.answer()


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
        await callback.message.edit_text(f"<s>{photo_summary(batch.drafts, tail='')}</s>\n\n❌ Photo discarded")
        await callback.answer()


@router.callback_query(F.data.startswith("x|"))
async def on_discard(callback: CallbackQuery) -> None:
    _, pending_id = callback.data.split("|")
    item = await _get(callback, pending_id)
    if item is None:
        return
    await pending.pop(pending_id)
    await callback.message.edit_text(f"<s>{card(item.value)}</s>\n\n❌ Discarded")
    await callback.answer()


# ── Photo sent again ─────────────────────────────────────────────────────────────────────


@router.callback_query(F.data.startswith("rr|") | F.data.startswith("rx|"))
async def on_resent_photo(callback: CallbackQuery) -> None:
    action, resend_id = callback.data.split("|")
    item = await resent.get(resend_id, callback.from_user.id)
    await resent.pop(resend_id)
    if item is None:
        await callback.answer("It expired. Send the photo again.", show_alert=True)
        await callback.message.edit_reply_markup(reply_markup=None)
        return
    await callback.answer()
    if action == "rx":
        await callback.message.edit_text(callback.message.html_text + "\n\n👍 I won't read it.")
        return
    await callback.message.edit_reply_markup(reply_markup=None)
    file_id, mime, caption, file_hash = item.value
    image = (await callback.bot.download(file_id)).read()  # Telegram keeps the photo: download it again
    await _read_photo(callback.message, callback.from_user.id, image, mime, caption, file_hash)


# ── Bank statement PDFs ──────────────────────────────────────────────────────────────────


@router.message(F.document & (F.document.mime_type == "application/pdf"))
async def on_pdf(message: Message) -> None:
    """Bank PDF → read by code (no AI), checked against the balances and reviewed in stages."""
    if await _reject(message):
        return
    if (message.document.file_size or 0) > MAX_PDF_BYTES:
        await message.answer("📄 The PDF is too big (max. 10 MB).")
        return
    await message.bot.send_chat_action(message.chat.id, "typing")
    pdf = (await message.bot.download(message.document.file_id)).read()  # in memory; never stored
    file_hash = hashlib.sha256(pdf).hexdigest()
    try:
        statement = read_statement(pdf)
    except UnknownStatement as e:
        await message.answer(f"📄 {escape(str(e))}")
        return
    except Exception:
        log.exception("Could not read the PDF")
        await message.answer("📄 I know the bank, but couldn't read the PDF (new format?). I saved nothing.")
        return
    if not statement.lines:
        await message.answer(f"📄 {escape(statement.bank)}: I found no transactions in this PDF.")
        return
    if not statement.ok:
        bad = [p for p in statement.periods if not p.ok]
        lines = [
            f"• {p.start:%d %b} – {p.end:%d %b}: {money(p.opening, p.currency or statement.currency)} + "
            f"{money(p.total, p.currency or statement.currency)} ≠ {money(p.closing, p.currency or statement.currency)}"
            for p in bad
        ]
        await message.answer(
            f"❌ <b>{escape(statement.bank)}</b>: what I read doesn't add up to the bank's balances in "
            f"{len(bad)} period(s), so I'm saving nothing:\n" + "\n".join(lines)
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
    """Shows the current stage's question (editing the message or in a new one), or finishes.

    Stages: report (saves nothing) → dups (✅) → groups (🧺) → starred (⭐) → done (❓ cards).
    Stages with nothing to ask are skipped.
    """
    while plan.stage != "done" and not _has_work(plan):
        _advance(plan)
    if plan.stage == "report":
        text, pages = report_text(plan)
        markup = report_keyboard(import_id, plan, pages)
        if markup is None:
            await imports.pop(import_id)  # everything matches and there is nothing to import: the end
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
        await imports.save(import_id, plan)  # every button of a PDF goes through here: progress is saved
    if edit:
        await message.edit_text(text, reply_markup=markup)
    else:
        await message.answer(text, reply_markup=markup)


async def _next_stage(callback: CallbackQuery, import_id: str, plan: StatementImport, closing: str | None) -> None:
    """Closes the current question (with `closing`, or just removing the buttons) and moves to the next stage."""
    if closing is None:
        await callback.message.edit_reply_markup(reply_markup=None)
    else:
        await callback.message.edit_text(closing)
    _advance(plan)
    await _show_stage(callback.message, callback.from_user.id, import_id, plan, edit=False)


async def _finish_import(message: Message, uid: int, import_id: str, plan: StatementImport) -> None:
    await imports.pop(import_id)
    parts = [f"✅ <b>{escape(plan.statement.bank)}</b>: saved {plan.saved}"]
    if plan.skipped:
        parts.append(f"{plan.skipped} were already logged")
    if plan.unsure:
        parts.append(f"{len(plan.unsure)} left: pick their category 👇")
    await message.answer(" · ".join(parts))
    if plan.unsure:
        _, cats, history = await _context(uid)
        await _send_drafts(message, uid, plan.unsure, cats, history)


async def _get_import(callback: CallbackQuery, import_id: str) -> StatementImport | None:
    item = await imports.get(import_id, callback.from_user.id)
    if item is None:
        await callback.answer("This import expired or already finished. Send the PDF again.", show_alert=True)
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
    """After the report: import what is missing, or keep it as a check only."""
    _, import_id, action = callback.data.split("|")
    plan = await _get_import(callback, import_id)
    if plan is None or plan.stage != "report":
        return
    await callback.answer()
    if action == "no":
        await imports.pop(import_id)
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.answer("👍 Check only: I saved nothing.")
        return
    await _next_stage(callback, import_id, plan, closing=None)  # the report stays as a record


@router.callback_query(F.data.startswith("sd|"))
async def on_import_duplicates(callback: CallbackQuery) -> None:
    """List of repeated ones: either they are all the same, or I review them one by one."""
    _, import_id, action = callback.data.split("|")
    plan = await _get_import(callback, import_id)
    if plan is None or plan.stage != "dups":
        return
    await callback.answer()
    if action == "all":
        plan.skipped += len(plan.duplicates)
        await _next_stage(callback, import_id, plan, f"🔁 {len(plan.duplicates)} already logged: not imported.")
    else:
        plan.one_by_one, plan.index = True, 0
        await _show_stage(callback.message, callback.from_user.id, import_id, plan, edit=True)


@router.callback_query(F.data.startswith("sw|"))
async def on_import_duplicate_one(callback: CallbackQuery) -> None:
    """One by one: "it's the same" (not imported) or "it's another" (moves on to pick a category)."""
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
    pending_ids = {id(d) for d in plan.unsure} | {id(d) for d, _ in plan.starred}  # by identity, not by ==
    others = sum(1 for d, _ in plan.duplicates if id(d) in pending_ids)
    closing = f"🔁 Repeated ones reviewed: {total - others} already logged" + (f", {others} new." if others else ".")
    await _next_stage(callback, import_id, plan, closing)


@router.callback_query(F.data.startswith("sg|"))
async def on_import_groups(callback: CallbackQuery) -> None:
    """List of groups (several charges = one entry of mine): either all are right, or one by one."""
    _, import_id, action = callback.data.split("|")
    plan = await _get_import(callback, import_id)
    if plan is None or plan.stage != "groups":
        return
    await callback.answer()
    if action == "all":
        charges = sum(len(ds) for _, ds in plan.groups)
        plan.skipped += charges
        await _next_stage(callback, import_id, plan, f"🧺 {charges} charges were already in your combined entries.")
    else:
        plan.one_by_one, plan.index = True, 0
        await _show_stage(callback.message, callback.from_user.id, import_id, plan, edit=True)


@router.callback_query(F.data.startswith("sh|"))
async def on_import_group_one(callback: CallbackQuery) -> None:
    """One group: "yes, that's my entry" (its charges are not imported) or "no" (they move on to be imported)."""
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
    await _next_stage(callback, import_id, plan, f"🧺 Groups reviewed ({total}).")


@router.callback_query(F.data.startswith("ss|"))
async def on_import_starred(callback: CallbackQuery) -> None:
    """New ones with a ⭐: saved all together, or moved to individual cards."""
    _, import_id, action = callback.data.split("|")
    plan = await _get_import(callback, import_id)
    if plan is None or plan.stage != "starred":
        return
    await callback.answer()
    uid = callback.from_user.id
    if action == "save":
        async with session() as s, s.begin():  # a single database transaction: /undo deletes the whole batch
            methods = {m.name: m for m in await repository.payment_methods(s, uid)}
            for draft, category_id in plan.starred:
                s.add_all(_to_transactions(draft, uid, category_id, methods))
        sheets_sync.schedule(uid)
        plan.saved += len(plan.starred)
        closing = f"⭐ Saved {len(plan.starred)} with their ⭐. (/undo deletes them all together)"
    else:
        plan.unsure = [d for d, _ in plan.starred] + plan.unsure  # with their ⭐ marked on the card
        closing = f"⭐ The {len(plan.starred)} with a ⭐ go one by one, below."
    plan.starred = []
    await _next_stage(callback, import_id, plan, closing)


@router.callback_query(F.data.startswith("sx|"))
async def on_import_cancel(callback: CallbackQuery) -> None:
    _, import_id = callback.data.split("|")
    if plan := await _get_import(callback, import_id):
        await imports.pop(import_id)
        extra = f" {plan.saved} were already saved: /undo deletes them." if plan.saved else " I saved nothing."
        await callback.message.edit_text(f"❌ Import from {escape(plan.statement.bank)} cancelled.{extra}")
        await callback.answer()
