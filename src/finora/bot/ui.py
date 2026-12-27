"""Cómo se ven los mensajes y botones del bot. Nada de lógica de negocio aquí."""

from collections import Counter
from decimal import Decimal
from html import escape

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from finora.db.models import Category, PaymentMethod, Transaction
from finora.importers.statement import StatementImport
from finora.parsing import Draft

KIND_ICON = {"expense": "🧾", "income": "💰", "transfer": "🔁"}
SOURCE_ICON = {"audio": " 🎙", "photo": " 📷", "pdf": " 📄"}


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
    source = SOURCE_ICON.get(draft.source, "")
    return f"{KIND_ICON[draft.kind]} <b>{escape(draft.description)}</b>{source}\n{line}"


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


def method_keyboard(
    pending_id: str, methods: list[PaymentMethod], prefix: str = "m", back: str = "b"
) -> InlineKeyboardMarkup:
    """Elegir medio de pago. `prefix`/`back` cambian para la foto entera ("fm"/"fb") o un movimiento."""
    buttons = [InlineKeyboardButton(text=m.name, callback_data=f"{prefix}|{pending_id}|{m.id}") for m in methods]
    rows = [buttons[i : i + 3] for i in range(0, len(buttons), 3)]
    rows.append(
        [
            InlineKeyboardButton(text="Sin medio", callback_data=f"{prefix}|{pending_id}|0"),
            InlineKeyboardButton(text="↩️ Volver", callback_data=f"{back}|{pending_id}"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def main_method(drafts: list[Draft]) -> tuple[str | None, str | None]:
    """El medio de pago de la foto (el más común entre sus movimientos) y por qué se eligió."""
    method = Counter(d.payment_method for d in drafts).most_common(1)[0][0]
    hint = next((d.method_hint for d in drafts if d.payment_method == method), None)
    return method, hint


PHOTO_ASK = "¿Es correcto el medio de pago?"
PHOTO_CONFIRMED = "✅ Medio confirmado. Ahora la categoría de cada uno 👇"


def photo_summary(drafts: list[Draft], tail: str = PHOTO_ASK) -> str:
    """Lo que leí de una foto, para revisar de un vistazo antes de categorizar."""
    method, hint = main_method(drafts)
    lines = []
    for d in drafts:
        other = f" · <i>{escape(d.payment_method or 'sin medio')}</i>" if d.payment_method != method else ""
        lines.append(f"• {d.date:%d/%m} · {escape(d.description)} · {money(d.signed_amount, d.currency)}{other}")
    n = len(drafts)
    head = f"📷 Leí <b>{n} movimiento{'s' if n > 1 else ''}</b>:"
    if method:
        why = f" <i>({escape(hint)})</i>" if hint else ""
        medio = f"💳 Medio de pago: <b>{escape(method)}</b>{why}"
    else:
        medio = "💳 Medio de pago: <b>no lo identifiqué</b>"
    return f"{head}\n" + "\n".join(lines) + f"\n\n{medio}" + (f"\n\n{tail}" if tail else "")


def photo_confirm_keyboard(batch_id: str, drafts: list[Draft]) -> InlineKeyboardMarkup:
    method, _ = main_method(drafts)
    ok = "✅ Sí, es correcto" if method else "➡️ Seguir sin medio"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=ok, callback_data=f"fo|{batch_id}"),
                InlineKeyboardButton(text="💳 Cambiar", callback_data=f"fp|{batch_id}"),
            ],
            [InlineKeyboardButton(text="❌ Descartar la foto", callback_data=f"fx|{batch_id}")],
        ]
    )


HELP = """<b>Finora</b> · tus gastos por chat

Escríbeme un gasto o ingreso y te pregunto la categoría:
• <code>lidl 14.60 n26</code>
• <code>almuerzo 18 soles efectivo ayer</code>
• <code>+500 sueldo bnp</code> (el + indica ingreso)
• <code>pasé 10 de bnp a n26</code> (transferencia)
• <code>ayer 45 soles de taxi y 18 dólares de netflix con la bcp crédito</code>

También puedes:
🎙 mandarme una <b>nota de voz</b> dictando el gasto;
📷 mandarme una <b>foto de la boleta</b> o una <b>captura de tu app del banco</b>
   (puedes poner el medio de pago en el comentario de la foto, ej. <code>n26</code>);
📄 mandarme el <b>PDF del estado de cuenta</b> (BCP ahorros o tarjeta Visa, N26, BNP Paribas o Revolut):
   lo comparo con lo que ya tienes y te pregunto por lo que parezca repetido.

Comandos:
/resumen · gastos del mes por categoría
/deshacer · borra lo último que registraste (o el último lote de un PDF)
/conectar · conecta tu Google Sheet (se actualiza solo)
/sincronizar · reescribe tu Sheet ahora
/medios · tus medios de pago
/medio <i>Nombre MONEDA [últimos 4]</i> · añade o edita uno
   (ej. <code>/medio Revolut EUR</code>, o <code>/medio N26 EUR 4821</code> para reconocer la tarjeta en las boletas)"""


# ── Estados de cuenta (PDF) ──────────────────────────────────────────────────────────────

PAGE_BUDGET = 3300  # Telegram corta a los 4096 caracteres (con las etiquetas HTML): dejo margen


def paginate(lines: list[str], budget: int = PAGE_BUDGET) -> list[list[str]]:
    """Parte una lista larga en páginas que quepan en un mensaje de Telegram."""
    pages: list[list[str]] = [[]]
    size = 0
    for line in lines:
        if pages[-1] and size + len(line) + 1 > budget:
            pages.append([])
            size = 0
        pages[-1].append(line)
        size += len(line) + 1
    return pages


def _short(draft: Draft) -> str:
    return f"{escape(draft.description[:24])} {money(draft.signed_amount, draft.currency)}"


def _group_line(existing: Transaction, drafts: list[Draft]) -> str:
    parts = " + ".join(_short(d) for d in drafts[:3]) + (f" + {len(drafts) - 3} más" if len(drafts) > 3 else "")
    return (
        f"• {existing.date:%d/%m} <b>{escape(existing.description[:28])}</b> "
        f"{money(existing.amount, existing.currency)} = {parts}"
    )


def report_text(plan: StatementImport) -> tuple[str, int]:
    """El informe de verificación: qué cuadra con lo que anoté y qué no. No guarda nada."""
    st = plan.statement
    n_periods = len({(p.start, p.end) for p in st.periods})  # la tarjeta BCP trae uno por moneda
    what = "el periodo cuadra" if n_periods == 1 else f"los {n_periods} meses cuadran"
    grouped = sum(len(ds) for _, ds in plan.groups)
    head = [
        f"📄 <b>{escape(st.bank)}</b> · {st.start:%d/%m/%Y} – {st.end:%d/%m/%Y} · {len(st.lines)} movimientos",
        f"✅ {what} con los saldos del banco",
        "",
        "<b>Comparado con lo que anotaste:</b>",
        f"✅ {len(plan.duplicates)} coinciden uno a uno",
    ]
    if plan.groups:
        head.append(f"🧺 {len(plan.groups)} registros tuyos juntan {grouped} cargos del banco")
    head.append(f"➕ {plan.missing} están en el banco y no los anotaste")
    if plan.orphans:
        head.append(f"➖ {len(plan.orphans)} anotaste con {escape(plan.method)} y el banco no los tiene")
    if plan.already:
        count, when = plan.already
        head.append(f"\n⚠️ Ya importaste este archivo el {when:%d/%m} ({count} movimientos).")
    if not plan.groups and not plan.missing and not plan.orphans:
        head.append("\n🎉 Todo cuadra con lo que anotaste.")

    lines: list[str] = []
    if plan.groups:
        lines += ["", "🧺 <b>Tu registro = varios cargos del banco</b>"] + [_group_line(t, ds) for t, ds in plan.groups]
    missing = [d for d, _ in plan.starred] + plan.unsure
    if missing:
        lines += ["", "➕ <b>En el banco, no anotados</b>"]
        lines += [f"• {d.date:%d/%m} {_short(d)}" for d in sorted(missing, key=lambda d: d.date)]
    if plan.orphans:
        lines += ["", f"➖ <b>Anotados con {escape(plan.method)}, el banco no los tiene</b>"]
        lines += [
            f"• {t.date:%d/%m} {escape(t.description[:28])} {money(t.amount, t.currency)}"
            for t in sorted(plan.orphans, key=lambda t: t.date)
        ]
    pages = paginate(lines, budget=PAGE_BUDGET - 600) if lines else [[]]
    page = min(plan.page, len(pages) - 1)
    return "\n".join(head + pages[page]) + _page_footer(page, len(pages)), len(pages)


def report_keyboard(import_id: str, plan: StatementImport, total: int) -> InlineKeyboardMarkup | None:
    """Importar es opcional: solo si hay algo que importar o grupos que confirmar."""
    rows = []
    if plan.missing or plan.groups:
        label = f"➕ Importar los {plan.missing} que faltan" if plan.missing else "🧺 Revisar los grupos"
        rows.append([InlineKeyboardButton(text=label, callback_data=f"si|{import_id}|go")])
        rows.append([InlineKeyboardButton(text="👍 Listo, no importar nada", callback_data=f"si|{import_id}|no")])
    if nav := _nav(import_id, min(plan.page, total - 1), total):
        rows.append(nav)
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def groups_text(plan: StatementImport) -> tuple[str, int]:
    pages = paginate([_group_line(t, ds) for t, ds in plan.groups])
    page = min(plan.page, len(pages) - 1)
    head = (
        f"🧺 <b>{len(plan.groups)} registros tuyos parecen juntar varios cargos</b>\n"
        "<i>La suma coincide al céntimo, pero puede ser casualidad: revísalos.</i>\n\n"
    )
    return head + "\n".join(pages[page]) + _page_footer(page, len(pages)), len(pages)


def groups_keyboard(import_id: str, page: int, total: int) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="✅ Son correctos, no importarlos", callback_data=f"sg|{import_id}|all")],
        [InlineKeyboardButton(text="🔍 Revisar uno por uno", callback_data=f"sg|{import_id}|one")],
    ]
    if nav := _nav(import_id, page, total):
        rows.append(nav)
    rows.append([InlineKeyboardButton(text=CANCEL_IMPORT, callback_data=f"sx|{import_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def group_card(plan: StatementImport) -> str:
    existing, drafts = plan.groups[plan.index]
    charges = "\n".join(f"    • {d.date:%d/%m} {_short(d)}" for d in drafts)
    return (
        f"🧺 <b>{plan.index + 1} de {len(plan.groups)}</b> · ¿Estos {len(drafts)} cargos son tu registro "
        f"<b>{escape(existing.description)}</b> {money(existing.amount, existing.currency)} "
        f"del {existing.date:%d/%m}?\n\n{charges}"
    )


def group_card_keyboard(import_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Sí, es mi registro", callback_data=f"sh|{import_id}|same"),
                InlineKeyboardButton(text="➕ No, son otros", callback_data=f"sh|{import_id}|other"),
            ],
            [InlineKeyboardButton(text="⏩ Los que quedan son correctos", callback_data=f"sh|{import_id}|rest")],
            [InlineKeyboardButton(text=CANCEL_IMPORT, callback_data=f"sx|{import_id}")],
        ]
    )


def _dup_line(draft: Draft, existing: Transaction) -> str:
    """ "PDF ↔ mi registro": del registro solo lo que difiere (fecha o monto)."""
    differs = []
    if existing.amount != draft.signed_amount:
        differs.append(money(existing.amount, existing.currency))
    if existing.date != draft.date:
        differs.append(f"{existing.date:%d/%m}")
    extra = f" ({', '.join(differs)})" if differs else ""
    return (
        f"• {draft.date:%d/%m} {escape(draft.description[:28])} · {money(draft.signed_amount, draft.currency)}"
        f" ↔ <i>{escape(existing.description[:24])}{extra}</i>"
    )


def _page_footer(page: int, total: int) -> str:
    return f"\n<i>Página {page + 1} de {total}</i>" if total > 1 else ""


def duplicates_text(plan: StatementImport) -> tuple[str, int]:
    pages = paginate([_dup_line(d, t) for d, t in plan.duplicates])
    page = min(plan.page, len(pages) - 1)
    head = (
        f"🔁 <b>{len(plan.duplicates)} movimientos parecen ya registrados</b>\n"
        "<i>PDF ↔ lo que ya tienes · entre paréntesis, lo que difiere</i>\n\n"
    )
    return head + "\n".join(pages[page]) + _page_footer(page, len(pages)), len(pages)


def _nav(import_id: str, page: int, total: int) -> list[InlineKeyboardButton]:
    if total <= 1:
        return []
    row = []
    if page > 0:
        row.append(InlineKeyboardButton(text="◀️", callback_data=f"sp|{import_id}|{page - 1}"))
    if page < total - 1:
        row.append(InlineKeyboardButton(text="▶️", callback_data=f"sp|{import_id}|{page + 1}"))
    return row


CANCEL_IMPORT = "❌ Cancelar"


def duplicates_keyboard(import_id: str, page: int, total: int) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="✅ Son los mismos, no importarlos", callback_data=f"sd|{import_id}|all")],
        [InlineKeyboardButton(text="🔍 Revisar uno por uno", callback_data=f"sd|{import_id}|one")],
    ]
    if nav := _nav(import_id, page, total):
        rows.append(nav)
    rows.append([InlineKeyboardButton(text=CANCEL_IMPORT, callback_data=f"sx|{import_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def duplicate_card(plan: StatementImport, method_names: dict[int, str]) -> str:
    draft, existing = plan.duplicates[plan.index]
    method = method_names.get(existing.payment_method_id, "sin medio") if existing.payment_method_id else "sin medio"
    return (
        f"🔁 <b>{plan.index + 1} de {len(plan.duplicates)}</b> · Este pago parece que ya lo registraste:\n\n"
        f"📄 En el PDF: <b>{escape(draft.description)}</b>\n"
        f"    {money(draft.signed_amount, draft.currency)} · {draft.date:%d/%m/%Y}\n"
        f"🗂 Ya tienes: <b>{escape(existing.description)}</b>\n"
        f"    {money(existing.amount, existing.currency)} · {escape(method)} · {existing.date:%d/%m/%Y}"
    )


def duplicate_card_keyboard(import_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Es el mismo", callback_data=f"sw|{import_id}|same"),
                InlineKeyboardButton(text="➕ Es otro, guardarlo", callback_data=f"sw|{import_id}|other"),
            ],
            [InlineKeyboardButton(text="⏩ Los que quedan son los mismos", callback_data=f"sw|{import_id}|rest")],
            [InlineKeyboardButton(text=CANCEL_IMPORT, callback_data=f"sx|{import_id}")],
        ]
    )


def starred_text(plan: StatementImport) -> tuple[str, int]:
    groups: dict[str, list[Draft]] = {}
    for draft, _ in plan.starred:
        groups.setdefault(draft.category_guess or "", []).append(draft)
    lines = []
    for name, drafts in sorted(groups.items(), key=lambda g: -len(g[1])):
        lines.append(f"\n⭐ <b>{escape(name)}</b> ({len(drafts)})")
        lines += [
            f"  {d.date:%d/%m} {escape(d.description[:32])} · {money(d.signed_amount, d.currency)}" for d in drafts
        ]
    pages = paginate(lines)
    page = min(plan.page, len(pages) - 1)
    head = f"⭐ <b>{len(plan.starred)} movimientos nuevos con categoría clara</b>"
    return head + "\n".join(pages[page]) + _page_footer(page, len(pages)), len(pages)


def starred_keyboard(import_id: str, page: int, total: int, count: int) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=f"✅ Guardar los {count} con su ⭐", callback_data=f"ss|{import_id}|save")],
        [InlineKeyboardButton(text="🔍 Revisar uno por uno", callback_data=f"ss|{import_id}|one")],
    ]
    if nav := _nav(import_id, page, total):
        rows.append(nav)
    rows.append([InlineKeyboardButton(text=CANCEL_IMPORT, callback_data=f"sx|{import_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def duplicate_warning(draft: Draft, existing: Transaction, method: str | None) -> str:
    """Texto + borrador: la pregunta de duplicado al guardar un texto, audio o foto."""
    return (
        f"{card(draft)}\n\n🔁 <b>Este pago parece que ya lo registraste:</b>\n"
        f"• {escape(existing.description)} · {money(existing.amount, existing.currency)}"
        f" · {escape(method or 'sin medio')} · {existing.date:%d/%m/%Y}\n\n¿Lo guardo igual?"
    )


def duplicate_warning_keyboard(pending_id: str, category_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="➕ Es otro, guardarlo", callback_data=f"c|{pending_id}|{category_id}|f"),
                InlineKeyboardButton(text="✅ Es el mismo, no guardar", callback_data=f"x|{pending_id}"),
            ]
        ]
    )


def yes_no_keyboard(yes: tuple[str, str], no: tuple[str, str]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=yes[0], callback_data=yes[1]),
                InlineKeyboardButton(text=no[0], callback_data=no[1]),
            ]
        ]
    )
