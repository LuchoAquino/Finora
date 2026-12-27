"""A bank statement already read and checked → comparison with what I logged and, if I want, import.

    Statement (finora.statements) ──▶ plan_import() ──▶ StatementImport
                                                          ├─ duplicates: one to one with an entry of mine   ✅
                                                          ├─ groups:     several charges = one entry of mine 🧺
                                                          ├─ starred:    not logged, with a clear ⭐        ➕
                                                          ├─ unsure:     not logged, without a ⭐           ➕
                                                          └─ orphans:    logged, the bank doesn't have them ➖

The usual case is CHECKING (I log with receipts, voice notes and text; the PDF is there to verify):
the bot shows the report and saves nothing. Only if I tap "Import the missing" does it go through the
stages: ✅ confirm repeated → 🧺 confirm groups → ⭐ save in one batch → ❓ one by one.

This is pure logic (no Telegram, no database): the bot passes in what I already have saved.

The "clear" ⭐ comes, in order, from:
1. a fixed rule for the banks' codes ("IMPUESTO ITF" → Bank fees, "Sent from N26" → Own transfer),
2. a transfer to/from my own name (OWN_NAMES) → Own transfer, and
3. my history (same or very similar description, like the usual ⭐).
Even though they are confirmed in one batch, the bot shows the list by category before saving.
"""

import datetime as dt
from dataclasses import dataclass, field

from finora import duplicates
from finora.categorize import OWN_TRANSFER, CategorySuggester, is_own_name, rule_category
from finora.db.models import Category, PaymentMethod, Transaction
from finora.parsing import Draft
from finora.statements import Statement, StatementLine


@dataclass
class StatementImport:
    statement: Statement
    method: str  # the payment method for the whole PDF ("N26")
    file_hash: str
    duplicates: list[tuple[Draft, Transaction]] = field(default_factory=list)
    groups: list[tuple[Transaction, list[Draft]]] = field(default_factory=list)  # (my entry, its charges)
    starred: list[tuple[Draft, int]] = field(default_factory=list)  # (draft, category_id)
    unsure: list[Draft] = field(default_factory=list)
    orphans: list[Transaction] = field(default_factory=list)
    already: tuple[int, dt.datetime] | None = None  # if I already imported this very file: (how many, when)
    # State of the conversation: the bot moves one question at a time.
    stage: str = "report"  # report → dups → groups → starred → done
    one_by_one: bool = False  # True: reviewing the stage one by one (otherwise, the list is shown)
    index: int = 0  # where I am in the one-by-one review
    page: int = 0
    saved: int = 0
    skipped: int = 0  # charges I confirmed as "already logged" (repeated or inside a group)

    @property
    def missing(self) -> int:
        return len(self.starred) + len(self.unsure)


@dataclass
class Classifier:
    """Decides the ⭐ of a new transaction from the PDF (or None if there isn't a clear one)."""

    categories: list[Category]
    suggester: CategorySuggester
    own_names: list[str]

    def category_id(self, draft: Draft) -> int | None:
        by_name = {c.name: c.id for c in self.categories}
        ruled = rule_category(draft.raw_text or "")
        if ruled is None and is_own_name(draft.description, self.own_names):
            ruled = OWN_TRANSFER
        if ruled and ruled in by_name:
            return by_name[ruled]
        return self.suggester.suggest(draft.description)

    def place(self, draft: Draft, plan: StatementImport) -> None:
        """Puts the draft in ⭐ or in ❓ depending on whether it has a clear category."""
        category_id = self.category_id(draft)
        if category_id is None:
            plan.unsure.append(draft)
            return
        draft.category_guess = next(c.name for c in self.categories if c.id == category_id)
        plan.starred.append((draft, category_id))


def to_draft(line: StatementLine, statement: Statement, method: str, file_hash: str) -> Draft:
    return Draft(
        description=line.description,
        amount=abs(line.amount),
        currency=line.currency or statement.currency,
        date=line.date,
        kind="income" if line.amount > 0 else "expense",
        payment_method=method,
        currency_explicit=True,  # the bank says the currency, there is no guessing
        raw_text=line.raw,
        source="pdf",
        file_hash=file_hash,
        duplicate_checked=True,  # it already went through this module's duplicate search
    )


def plan_import(
    statement: Statement,
    method: PaymentMethod,
    existing: list[Transaction],
    classifier: Classifier,
    file_hash: str,
) -> StatementImport:
    result = StatementImport(statement, method.name, file_hash)
    candidates = [
        duplicates.Candidate(ln.date, ln.amount, ln.currency or statement.currency, method.id) for ln in statement.lines
    ]
    drafts = [to_draft(ln, statement, method.name, file_hash) for ln in statement.lines]

    # 1) One to one.
    matches = duplicates.match(candidates, existing)
    result.duplicates = [(d, m) for d, m in zip(drafts, matches, strict=True) if m is not None]
    used = {m.id for m in matches if m is not None}
    left = [i for i, m in enumerate(matches) if m is None]
    left_existing = [t for t in existing if t.id not in used]

    # 2) Groups among what is left on each side.
    grouped: set[int] = set()
    for t, positions in duplicates.find_groups([candidates[i] for i in left], left_existing):
        members = [left[p] for p in positions]
        grouped.update(members)
        result.groups.append((t, [drafts[i] for i in members]))

    # 3) What the bank has and I don't: ⭐ or ❓.
    for i in left:
        if i not in grouped:
            classifier.place(drafts[i], result)

    # 4) What I logged with this method, within the period, and the bank doesn't have.
    in_group = {t.id for t, _ in result.groups}
    result.orphans = [
        t
        for t in left_existing
        if t.id not in in_group
        and t.payment_method_id == method.id
        and t.currency in statement.currencies
        and statement.start <= t.date <= statement.end
    ]

    return result


def lookup_window(statement: Statement) -> tuple[dt.date, dt.date]:
    """The dates to search for duplicates in: the PDF's period ±3 days.

    A purchase can be earlier than the period: the card charges it in the cycle when it is processed."""
    margin = dt.timedelta(days=duplicates.MAX_DAYS)
    return min(statement.start, *(ln.date for ln in statement.lines)) - margin, statement.end + margin
