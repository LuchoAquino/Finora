"""What the bot's messages and buttons look like. No business logic here."""

from collections import Counter
from decimal import Decimal
from html import escape

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from finora.db.models import Category, PaymentMethod, Transaction
from finora.importers.statement import StatementImport
from finora.parsing import Draft

KIND_ICON = {"expense": "🧾", "income": "💰", "transfer": "🔁"}
SOURCE_ICON = {"audio": " 🎙", "photo": " 📷", "pdf": " 📄"}


CURRENCY_SYMBOL = {"EUR": "€", "PEN": "S/", "USD": "US$"}


def money(amount: Decimal, currency: str) -> str:
    """−€1,534.80 · −S/18.00 · −US$5.00."""
    sign = "−" if amount < 0 else ""
    symbol = CURRENCY_SYMBOL.get(currency, f"{currency} ")
    return f"{sign}{symbol}{abs(amount):,.2f}"


def card(draft: Draft) -> str:
    """The draft as text: what I understood from the message."""
    if draft.kind == "transfer":
        line = f"{money(draft.amount, draft.currency)} · {draft.date:%d %b %Y}"
    else:
        method = escape(draft.payment_method) if draft.payment_method else "💳 <i>no payment method</i>"
        line = f"{money(draft.signed_amount, draft.currency)} · {method} · {draft.date:%d %b %Y}"
    source = SOURCE_ICON.get(draft.source, "")
    return f"{KIND_ICON[draft.kind]} <b>{escape(draft.description)}</b>{source}\n{line}"


def category_keyboard(pending_id: str, cats: list[Category], starred: int | None) -> InlineKeyboardMarkup:
    """Category buttons (2 per row, the ⭐ first) + payment method and discard."""
    buttons = [
        InlineKeyboardButton(text=("⭐ " if c.id == starred else "") + c.name, callback_data=f"c|{pending_id}|{c.id}")
        for c in cats
    ]
    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    rows.append(
        [
            InlineKeyboardButton(text="💳 Payment method", callback_data=f"p|{pending_id}"),
            InlineKeyboardButton(text="❌ Discard", callback_data=f"x|{pending_id}"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def method_keyboard(
    pending_id: str, methods: list[PaymentMethod], prefix: str = "m", back: str = "b"
) -> InlineKeyboardMarkup:
    """Choose a payment method. `prefix`/`back` differ for a whole photo ("fm"/"fb") and a single transaction."""
    buttons = [InlineKeyboardButton(text=m.name, callback_data=f"{prefix}|{pending_id}|{m.id}") for m in methods]
    rows = [buttons[i : i + 3] for i in range(0, len(buttons), 3)]
    rows.append(
        [
            InlineKeyboardButton(text="No method", callback_data=f"{prefix}|{pending_id}|0"),
            InlineKeyboardButton(text="↩️ Back", callback_data=f"{back}|{pending_id}"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def main_method(drafts: list[Draft]) -> tuple[str | None, str | None]:
    """The photo's payment method (the most common among its transactions) and why it was chosen."""
    method = Counter(d.payment_method for d in drafts).most_common(1)[0][0]
    hint = next((d.method_hint for d in drafts if d.payment_method == method), None)
    return method, hint


PHOTO_ASK = "Are the payment method and the currency right?"
PHOTO_CONFIRMED = "✅ Confirmed. Now pick a category for each one 👇"


def photo_summary(drafts: list[Draft], tail: str = PHOTO_ASK) -> str:
    """What I read from a photo, to check at a glance before categorizing."""
    method, hint = main_method(drafts)
    lines = []
    for d in drafts:
        other = f" · <i>{escape(d.payment_method or 'no method')}</i>" if d.payment_method != method else ""
        lines.append(f"• {d.date:%d %b} · {escape(d.description)} · {money(d.signed_amount, d.currency)}{other}")
    n = len(drafts)
    head = f"📷 I read <b>{n} transaction{'s' if n > 1 else ''}</b>:"
    if method:
        why = f" <i>({escape(hint)})</i>" if hint else ""
        method_line = f"💳 Payment method: <b>{escape(method)}</b>{why}"
    else:
        method_line = "💳 Payment method: <b>not identified</b>"
    return f"{head}\n" + "\n".join(lines) + f"\n\n{method_line}" + (f"\n\n{tail}" if tail else "")


def photo_confirm_keyboard(batch_id: str, drafts: list[Draft]) -> InlineKeyboardMarkup:
    method, _ = main_method(drafts)
    ok = "✅ Yes, that's right" if method else "➡️ Continue without one"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=ok, callback_data=f"fo|{batch_id}"),
            ],
            [
                InlineKeyboardButton(text="💳 Method", callback_data=f"fp|{batch_id}"),
                InlineKeyboardButton(text="💱 Currency", callback_data=f"fc|{batch_id}"),
            ],
            [InlineKeyboardButton(text="❌ Discard the photo", callback_data=f"fx|{batch_id}")],
        ]
    )


def currency_keyboard(batch_id: str) -> InlineKeyboardMarkup:
    """The currency for every transaction of a photo, in case the AI misread it."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=f"{symbol} {code}", callback_data=f"fu|{batch_id}|{code}")
                for code, symbol in CURRENCY_SYMBOL.items()
            ],
            [InlineKeyboardButton(text="↩️ Back", callback_data=f"fb|{batch_id}")],
        ]
    )


HELP = """<b>Finora</b> · your expenses, by chat

Send me an expense or income and I'll ask for its category:
• <code>lidl 14.60 n26</code>
• <code>lunch 18 soles cash yesterday</code>
• <code>+500 salary bnp</code> (the + means income)
• <code>moved 10 from bnp to n26</code> (transfer)
• <code>yesterday 45 soles for a taxi and 18 dollars for netflix with bcp credit</code>

You can also send me:
🎙 a <b>voice note</b> saying the expense;
📷 a <b>photo of the receipt</b> or a <b>screenshot of your banking app</b>
   (you can write the payment method in the photo's caption, e.g. <code>n26</code>);
📄 the <b>bank statement PDF</b> (BCP savings or Visa card, N26, BNP Paribas or Revolut):
   I compare it with what you already have and ask about anything that looks repeated.

Commands:
/summary · this month's spending by category
/undo · delete the last thing you saved (or the last batch from a PDF)
/connect · connect your Google Sheet (it updates itself)
/sync · rewrite your Sheet now
/methods · your payment methods
/method <i>Name CURRENCY [last 4]</i> · add or edit one
   (e.g. <code>/method Revolut EUR</code>, or <code>/method N26 EUR 4821</code> to recognize the card on receipts)"""


# ── Bank statements (PDF) ────────────────────────────────────────────────────────────────

PAGE_BUDGET = 3300  # Telegram cuts at 4096 characters (HTML tags included): this leaves some margin


def paginate(lines: list[str], budget: int = PAGE_BUDGET) -> list[list[str]]:
    """Splits a long list into pages that fit in one Telegram message."""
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
    parts = " + ".join(_short(d) for d in drafts[:3]) + (f" + {len(drafts) - 3} more" if len(drafts) > 3 else "")
    return (
        f"• {existing.date:%d %b} <b>{escape(existing.description[:28])}</b> "
        f"{money(existing.amount, existing.currency)} = {parts}"
    )


def report_text(plan: StatementImport) -> tuple[str, int]:
    """The check report: what matches my records and what doesn't. It saves nothing."""
    st = plan.statement
    n_periods = len({(p.start, p.end) for p in st.periods})  # the BCP card has one per currency
    what = "the period adds up" if n_periods == 1 else f"all {n_periods} months add up"
    grouped = sum(len(ds) for _, ds in plan.groups)
    head = [
        f"📄 <b>{escape(st.bank)}</b> · {st.start:%d %b %Y} – {st.end:%d %b %Y} · {len(st.lines)} transactions",
        f"✅ {what} to the bank's balances",
        "",
        "<b>Compared with what you logged:</b>",
        f"✅ {len(plan.duplicates)} match one to one",
    ]
    if plan.groups:
        head.append(f"🧺 {len(plan.groups)} of your entries combine {grouped} bank charges")
    head.append(f"➕ {plan.missing} are in the bank and you didn't log them")
    if plan.orphans:
        head.append(f"➖ {len(plan.orphans)} you logged with {escape(plan.method)} and the bank doesn't have them")
    if plan.already:
        count, when = plan.already
        head.append(f"\n⚠️ You already imported this file on {when:%d %b} ({count} transactions).")
    if not plan.groups and not plan.missing and not plan.orphans:
        head.append("\n🎉 Everything matches what you logged.")

    lines: list[str] = []
    if plan.groups:
        lines += ["", "🧺 <b>One entry of yours = several bank charges</b>"]
        lines += [_group_line(t, ds) for t, ds in plan.groups]
    missing = [d for d, _ in plan.starred] + plan.unsure
    if missing:
        lines += ["", "➕ <b>In the bank, not logged</b>"]
        lines += [f"• {d.date:%d %b} {_short(d)}" for d in sorted(missing, key=lambda d: d.date)]
    if plan.orphans:
        lines += ["", f"➖ <b>Logged with {escape(plan.method)}, not in the bank</b>"]
        lines += [
            f"• {t.date:%d %b} {escape(t.description[:28])} {money(t.amount, t.currency)}"
            for t in sorted(plan.orphans, key=lambda t: t.date)
        ]
    pages = paginate(lines, budget=PAGE_BUDGET - 600) if lines else [[]]
    page = min(plan.page, len(pages) - 1)
    return "\n".join(head + pages[page]) + _page_footer(page, len(pages)), len(pages)


def report_keyboard(import_id: str, plan: StatementImport, total: int) -> InlineKeyboardMarkup | None:
    """Importing is optional: only if there is something to import or groups to confirm."""
    rows = []
    if plan.missing or plan.groups:
        label = f"➕ Import the {plan.missing} missing" if plan.missing else "🧺 Review the groups"
        rows.append([InlineKeyboardButton(text=label, callback_data=f"si|{import_id}|go")])
        rows.append([InlineKeyboardButton(text="👍 Done, import nothing", callback_data=f"si|{import_id}|no")])
    if nav := _nav(import_id, min(plan.page, total - 1), total):
        rows.append(nav)
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def groups_text(plan: StatementImport) -> tuple[str, int]:
    pages = paginate([_group_line(t, ds) for t, ds in plan.groups])
    page = min(plan.page, len(pages) - 1)
    head = (
        f"🧺 <b>{len(plan.groups)} of your entries seem to combine several charges</b>\n"
        "<i>The sum matches to the cent, but it could be a coincidence: check them.</i>\n\n"
    )
    return head + "\n".join(pages[page]) + _page_footer(page, len(pages)), len(pages)


def groups_keyboard(import_id: str, page: int, total: int) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="✅ They're right, don't import them", callback_data=f"sg|{import_id}|all")],
        [InlineKeyboardButton(text="🔍 Review one by one", callback_data=f"sg|{import_id}|one")],
    ]
    if nav := _nav(import_id, page, total):
        rows.append(nav)
    rows.append([InlineKeyboardButton(text=CANCEL_IMPORT, callback_data=f"sx|{import_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def group_card(plan: StatementImport) -> str:
    existing, drafts = plan.groups[plan.index]
    charges = "\n".join(f"    • {d.date:%d %b} {_short(d)}" for d in drafts)
    return (
        f"🧺 <b>{plan.index + 1} of {len(plan.groups)}</b> · Are these {len(drafts)} charges your entry "
        f"<b>{escape(existing.description)}</b> {money(existing.amount, existing.currency)} "
        f"from {existing.date:%d %b}?\n\n{charges}"
    )


def group_card_keyboard(import_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Yes, that's my entry", callback_data=f"sh|{import_id}|same"),
                InlineKeyboardButton(text="➕ No, they're different", callback_data=f"sh|{import_id}|other"),
            ],
            [InlineKeyboardButton(text="⏩ The rest are right", callback_data=f"sh|{import_id}|rest")],
            [InlineKeyboardButton(text=CANCEL_IMPORT, callback_data=f"sx|{import_id}")],
        ]
    )


def _dup_line(draft: Draft, existing: Transaction) -> str:
    """ "PDF ↔ my entry": from the entry, only what differs (date or amount)."""
    differs = []
    if existing.amount != draft.signed_amount:
        differs.append(money(existing.amount, existing.currency))
    if existing.date != draft.date:
        differs.append(f"{existing.date:%d %b}")
    extra = f" ({', '.join(differs)})" if differs else ""
    return (
        f"• {draft.date:%d %b} {escape(draft.description[:28])} · {money(draft.signed_amount, draft.currency)}"
        f" ↔ <i>{escape(existing.description[:24])}{extra}</i>"
    )


def _page_footer(page: int, total: int) -> str:
    return f"\n<i>Page {page + 1} of {total}</i>" if total > 1 else ""


def duplicates_text(plan: StatementImport) -> tuple[str, int]:
    pages = paginate([_dup_line(d, t) for d, t in plan.duplicates])
    page = min(plan.page, len(pages) - 1)
    head = (
        f"🔁 <b>{len(plan.duplicates)} transactions look already logged</b>\n"
        "<i>PDF ↔ what you already have · in brackets, what differs</i>\n\n"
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


CANCEL_IMPORT = "❌ Cancel"


def duplicates_keyboard(import_id: str, page: int, total: int) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="✅ They're the same, don't import", callback_data=f"sd|{import_id}|all")],
        [InlineKeyboardButton(text="🔍 Review one by one", callback_data=f"sd|{import_id}|one")],
    ]
    if nav := _nav(import_id, page, total):
        rows.append(nav)
    rows.append([InlineKeyboardButton(text=CANCEL_IMPORT, callback_data=f"sx|{import_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def duplicate_card(plan: StatementImport, method_names: dict[int, str]) -> str:
    draft, existing = plan.duplicates[plan.index]
    method = method_names.get(existing.payment_method_id, "no method") if existing.payment_method_id else "no method"
    return (
        f"🔁 <b>{plan.index + 1} of {len(plan.duplicates)}</b> · This payment looks already logged:\n\n"
        f"📄 In the PDF: <b>{escape(draft.description)}</b>\n"
        f"    {money(draft.signed_amount, draft.currency)} · {draft.date:%d %b %Y}\n"
        f"🗂 You have: <b>{escape(existing.description)}</b>\n"
        f"    {money(existing.amount, existing.currency)} · {escape(method)} · {existing.date:%d %b %Y}"
    )


def duplicate_card_keyboard(import_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ It's the same", callback_data=f"sw|{import_id}|same"),
                InlineKeyboardButton(text="➕ It's another, save it", callback_data=f"sw|{import_id}|other"),
            ],
            [InlineKeyboardButton(text="⏩ The rest are the same", callback_data=f"sw|{import_id}|rest")],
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
            f"  {d.date:%d %b} {escape(d.description[:32])} · {money(d.signed_amount, d.currency)}" for d in drafts
        ]
    pages = paginate(lines)
    page = min(plan.page, len(pages) - 1)
    head = f"⭐ <b>{len(plan.starred)} new transactions with a clear category</b>"
    return head + "\n".join(pages[page]) + _page_footer(page, len(pages)), len(pages)


def starred_keyboard(import_id: str, page: int, total: int, count: int) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=f"✅ Save all {count} with their ⭐", callback_data=f"ss|{import_id}|save")],
        [InlineKeyboardButton(text="🔍 Review one by one", callback_data=f"ss|{import_id}|one")],
    ]
    if nav := _nav(import_id, page, total):
        rows.append(nav)
    rows.append([InlineKeyboardButton(text=CANCEL_IMPORT, callback_data=f"sx|{import_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def duplicate_warning(draft: Draft, existing: Transaction, method: str | None) -> str:
    """Text + draft: the duplicate question when saving a text, a voice note or a photo."""
    other = existing.currency != draft.currency
    title = "This payment looks already logged, in another currency:" if other else "This payment looks already logged:"
    return (
        f"{card(draft)}\n\n🔁 <b>{title}</b>\n"
        f"• {escape(existing.description)} · {money(existing.amount, existing.currency)}"
        f" · {escape(method or 'no method')} · {existing.date:%d %b %Y}\n\nSave it anyway?"
    )


def duplicate_warning_keyboard(pending_id: str, category_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="➕ It's another, save it", callback_data=f"c|{pending_id}|{category_id}|f"),
                InlineKeyboardButton(text="✅ It's the same, don't save", callback_data=f"x|{pending_id}"),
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
