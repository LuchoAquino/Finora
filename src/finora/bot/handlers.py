"""Qué hace el bot con cada mensaje y cada botón.

Flujo de un mensaje de texto:
    texto ──▶ quick_parse (sin LLM) ──▶ ¿lo entendió? ──no──▶ llm.extract (Groq → Gemini)
                                              │                      │
                                              └──────────┬───────────┘
                                                         ▼
                                  un borrador por movimiento + ⭐ (CategorySuggester)
                                                         ▼
                                  tarjeta con botones de categoría
                                                         ▼
                        toco una categoría ──▶ se guarda en Postgres ──▶ "✅ Guardado"
"""

import datetime as dt
import logging
import uuid
from decimal import Decimal
from html import escape

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from finora import repository
from finora.billing import statement_date
from finora.bot.pending import PendingStore
from finora.bot.ui import HELP, card, category_keyboard, method_keyboard, money
from finora.categorize import CategorySuggester
from finora.config import get_settings
from finora.db.models import Category, PaymentMethod, Transaction
from finora.db.session import async_session_factory
from finora.llm import LLMUnavailable, extract
from finora.parsing import Draft, quick_parse

log = logging.getLogger(__name__)
router = Router()
pending = PendingStore()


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
    lines = [f"• {escape(m.name)} ({m.default_currency})" for m in methods]
    await message.answer("<b>Tus medios de pago</b>\n" + "\n".join(lines) + "\n\nAñade uno: /medio Nombre MONEDA")


@router.message(Command("medio"))
async def add_method(message: Message, command: CommandObject) -> None:
    if not allowed(message.from_user.id):
        return
    parts = (command.args or "").split()
    if len(parts) < 2 or parts[-1].upper() not in {"EUR", "PEN", "USD"}:
        await message.answer("Uso: <code>/medio Nombre MONEDA</code>, p. ej. <code>/medio Revolut EUR</code>")
        return
    name, currency = " ".join(parts[:-1])[:50], parts[-1].upper()
    async with session() as s, s.begin():
        await repository.ensure_user(s, message.from_user.id)
        await repository.get_or_create_payment_method(s, message.from_user.id, name, currency)
    await message.answer(f"✅ Medio de pago <b>{escape(name)}</b> ({currency}) listo.")


@router.message(Command("deshacer"))
async def undo(message: Message) -> None:
    if not allowed(message.from_user.id):
        return
    async with session() as s, s.begin():
        deleted = await repository.delete_last(s, message.from_user.id)
    if not deleted:
        await message.answer("No hay nada que deshacer.")
        return
    lines = [f"• {escape(t.description)} · {money(t.amount, t.currency)} · {t.date:%d/%m}" for t in deleted]
    await message.answer("🗑 Borrado:\n" + "\n".join(lines))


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


# ── Mensajes de texto: gasto/ingreso/transferencia ─────────────────────────────────────


@router.message(F.text & ~F.text.startswith("/"))
async def on_text(message: Message) -> None:
    uid = message.from_user.id
    if not allowed(uid):
        await message.answer(f"Finora es privado por ahora 🔒 (tu id: <code>{uid}</code>)")
        return
    settings = get_settings()
    today = repository.today(settings.timezone)

    async with session() as s, s.begin():
        await repository.ensure_user(s, uid)
        methods = await repository.payment_methods(s, uid)
        cats = await repository.categories(s, uid)
        history = await repository.category_history(s, uid)
    method_currency = {m.name: m.default_currency for m in methods}

    draft = quick_parse(message.text, method_currency, today, settings.default_currency)
    if draft:
        drafts = [draft]
    else:
        await message.bot.send_chat_action(message.chat.id, "typing")
        try:
            drafts = await extract(message.text, method_currency, [c.name for c in cats], today, settings)
        except LLMUnavailable:
            await message.answer(
                "😵 No pude interpretar el mensaje (la IA no responde o se acabó la cuota del día).\n"
                "Prueba con el formato simple: <code>lidl 14.60 n26</code>"
            )
            return
    if not drafts:
        await message.answer("No encontré ningún gasto en tu mensaje. Ejemplo: <code>lidl 14.60 n26</code>")
        return

    suggester = CategorySuggester(history)
    for d in drafts:
        pending_id = pending.add(uid, d)
        await message.answer(_card_text(d), reply_markup=_category_markup(pending_id, d, cats, suggester))


def _card_text(draft: Draft) -> str:
    return card(draft) + "\n\n¿Categoría?"


def _category_markup(pending_id: str, draft: Draft, cats: list[Category], suggester: CategorySuggester):
    # Una transferencia solo puede ir a categorías de transferencia, y un gasto nunca a ellas.
    options = [c for c in cats if c.is_transfer == (draft.kind == "transfer")]
    by_name = {c.name: c.id for c in options}
    starred = suggester.suggest(draft.description) or by_name.get(draft.category_guess or "")
    ids = suggester.order([c.id for c in options], starred if starred in by_name.values() else None)
    ordered = [next(c for c in options if c.id == i) for i in ids]
    return category_keyboard(pending_id, ordered, starred)


# ── Botones ──────────────────────────────────────────────────────────────────────────────


async def _get(callback: CallbackQuery, pending_id: str):
    item = pending.get(pending_id, callback.from_user.id)
    if item is None:
        await callback.answer("Este borrador expiró. Vuelve a mandar el mensaje.", show_alert=True)
        await callback.message.edit_reply_markup(reply_markup=None)
    return item


@router.callback_query(F.data.startswith("c|"))
async def on_category(callback: CallbackQuery) -> None:
    _, pending_id, category_id = callback.data.split("|")
    item = await _get(callback, pending_id)
    if item is None:
        return
    async with session() as s, s.begin():
        cat = await s.get(Category, int(category_id))
        if cat is None or cat.user_id != callback.from_user.id:
            await callback.answer("Categoría no válida", show_alert=True)
            return
        methods = {m.name: m for m in await repository.payment_methods(s, callback.from_user.id)}
        s.add_all(_to_transactions(item.draft, callback.from_user.id, cat.id, methods))
    pending.pop(pending_id)
    await callback.message.edit_text(f"{card(item.draft)}\n\n✅ Guardado · <b>{escape(cat.name)}</b>")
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
        item.draft.payment_method = method.name if method else None
        if method and not item.draft.currency_explicit:
            item.draft.currency = method.default_currency  # "lidl 14.60" + BCP → soles
        cats = await repository.categories(s, callback.from_user.id)
        history = await repository.category_history(s, callback.from_user.id)
    markup = _category_markup(pending_id, item.draft, cats, CategorySuggester(history))
    await callback.message.edit_text(_card_text(item.draft), reply_markup=markup)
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
    markup = _category_markup(pending_id, item.draft, cats, CategorySuggester(history))
    await callback.message.edit_reply_markup(reply_markup=markup)
    await callback.answer()


@router.callback_query(F.data.startswith("x|"))
async def on_discard(callback: CallbackQuery) -> None:
    _, pending_id = callback.data.split("|")
    item = await _get(callback, pending_id)
    if item is None:
        return
    pending.pop(pending_id)
    await callback.message.edit_text(f"<s>{card(item.draft)}</s>\n\n❌ Descartado")
    await callback.answer()
