"""Cómo se ven los mensajes y botones del bot. Nada de lógica de negocio aquí."""

from decimal import Decimal
from html import escape

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from finora.db.models import Category, PaymentMethod
from finora.parsing import Draft

KIND_ICON = {"expense": "🧾", "income": "💰", "transfer": "🔁"}


def money(amount: Decimal, currency: str) -> str:
    """Formato peruano/francés: −1.534,80 € · S/ −18,00 · US$ −5,00."""
    sign = "−" if amount < 0 else ""
    number = f"{abs(amount):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    if currency == "EUR":
        return f"{sign}{number} €"
    prefix = {"PEN": "S/", "USD": "US$"}.get(currency, currency)
    return f"{prefix} {sign}{number}"


def card(draft: Draft) -> str:
    """El texto del borrador: qué entendí del mensaje."""
    if draft.kind == "transfer":
        line = f"{money(draft.amount, draft.currency)} · {draft.date:%d/%m/%Y}"
    else:
        method = escape(draft.payment_method) if draft.payment_method else "💳 <i>sin medio de pago</i>"
        line = f"{money(draft.signed_amount, draft.currency)} · {method} · {draft.date:%d/%m/%Y}"
    return f"{KIND_ICON[draft.kind]} <b>{escape(draft.description)}</b>\n{line}"


def category_keyboard(pending_id: str, cats: list[Category], starred: int | None) -> InlineKeyboardMarkup:
    """Botones de categoría (2 por fila, la ⭐ primero) + medio de pago y descartar."""
    buttons = [
        InlineKeyboardButton(text=("⭐ " if c.id == starred else "") + c.name, callback_data=f"c|{pending_id}|{c.id}")
        for c in cats
    ]
    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    rows.append(
        [
            InlineKeyboardButton(text="💳 Medio de pago", callback_data=f"p|{pending_id}"),
            InlineKeyboardButton(text="❌ Descartar", callback_data=f"x|{pending_id}"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def method_keyboard(pending_id: str, methods: list[PaymentMethod]) -> InlineKeyboardMarkup:
    buttons = [InlineKeyboardButton(text=m.name, callback_data=f"m|{pending_id}|{m.id}") for m in methods]
    rows = [buttons[i : i + 3] for i in range(0, len(buttons), 3)]
    rows.append(
        [
            InlineKeyboardButton(text="Sin medio", callback_data=f"m|{pending_id}|0"),
            InlineKeyboardButton(text="↩️ Volver", callback_data=f"b|{pending_id}"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


HELP = """<b>Finora</b> · tus gastos por chat

Escríbeme un gasto o ingreso y te pregunto la categoría:
• <code>lidl 14.60 n26</code>
• <code>almuerzo 18 soles efectivo ayer</code>
• <code>+500 sueldo bnp</code> (el + indica ingreso)
• <code>pasé 10 de bnp a n26</code> (transferencia)
• <code>ayer 45 soles de taxi y 18 dólares de netflix con la bcp crédito</code>

Comandos:
/resumen · gastos del mes por categoría
/deshacer · borra lo último que registraste
/medios · tus medios de pago
/medio <i>Nombre MONEDA</i> · añade uno (ej. <code>/medio Revolut EUR</code>)"""
