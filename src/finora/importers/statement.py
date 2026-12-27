"""Un estado de cuenta ya leído y verificado → comparación con lo que anoté y, si quiero, importación.

    Statement (finora.statements) ──▶ plan_import() ──▶ StatementImport
                                                          ├─ duplicates: uno a uno con un registro mío   ✅
                                                          ├─ groups:     varios cargos = un registro mío 🧺
                                                          ├─ starred:    no anotados, con ⭐ clara       ➕
                                                          ├─ unsure:     no anotados, sin ⭐             ➕
                                                          └─ orphans:    anotados, el banco no los tiene ➖

Lo normal es VERIFICAR (yo anoto con boletas, audios y texto; el PDF sirve para comprobar):
el bot muestra el informe y no guarda nada. Solo si toco "Importar los que faltan" pasa por
las etapas: ✅ confirmar repetidos → 🧺 confirmar grupos → ⭐ guardar en lote → ❓ uno por uno.

Es lógica pura (sin Telegram ni base de datos): el bot le pasa lo que ya tengo guardado.

La ⭐ "clara" sale, en orden, de:
1. una regla fija de los códigos del banco ("IMPUESTO ITF" → Bank fees, "Sent from N26" → Abono -> Tarjeta),
2. una transferencia a/de mi propio nombre (OWN_NAMES) → Abono -> Tarjeta, y
3. mi historial (misma descripción o muy parecida, como la ⭐ de siempre).
Aunque se confirmen en lote, el bot muestra la lista agrupada por categoría antes de guardar.
"""

import datetime as dt
from dataclasses import dataclass, field

from finora import duplicates
from finora.categorize import CategorySuggester, is_own_name, rule_category
from finora.db.models import Category, PaymentMethod, Transaction
from finora.parsing import Draft
from finora.statements import Statement, StatementLine

OWN_TRANSFER = "Abono -> Tarjeta"


@dataclass
class StatementImport:
    statement: Statement
    method: str  # el medio de pago de todo el PDF ("N26")
    file_hash: str
    duplicates: list[tuple[Draft, Transaction]] = field(default_factory=list)
    groups: list[tuple[Transaction, list[Draft]]] = field(default_factory=list)  # (mi registro, sus cargos)
    starred: list[tuple[Draft, int]] = field(default_factory=list)  # (borrador, category_id)
    unsure: list[Draft] = field(default_factory=list)
    orphans: list[Transaction] = field(default_factory=list)
    already: tuple[int, dt.datetime] | None = None  # si ya importé este mismo archivo: (cuántos, cuándo)
    # Estado de la conversación: el bot avanza de a una pregunta.
    stage: str = "report"  # report → dups → groups → starred → done
    one_by_one: bool = False  # True: revisando la etapa de a uno (si no, se ve la lista)
    index: int = 0  # por cuál voy en la revisión de a uno
    page: int = 0
    saved: int = 0
    skipped: int = 0  # cargos que confirmé como "ya anotados" (repetidos o dentro de un grupo)

    @property
    def missing(self) -> int:
        return len(self.starred) + len(self.unsure)


@dataclass
class Classifier:
    """Decide la ⭐ de un movimiento nuevo del PDF (o None si no hay una clara)."""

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
        """Pone el borrador en ⭐ o en ❓ según haya categoría clara."""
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
        currency_explicit=True,  # la moneda la dice el banco, no se adivina
        raw_text=line.raw,
        source="pdf",
        file_hash=file_hash,
        duplicate_checked=True,  # ya pasó por la búsqueda de duplicados de este módulo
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

    # 1) Uno a uno.
    matches = duplicates.match(candidates, existing)
    result.duplicates = [(d, m) for d, m in zip(drafts, matches, strict=True) if m is not None]
    used = {m.id for m in matches if m is not None}
    left = [i for i, m in enumerate(matches) if m is None]
    left_existing = [t for t in existing if t.id not in used]

    # 2) Grupos entre lo que sobró de cada lado.
    grouped: set[int] = set()
    for t, positions in duplicates.find_groups([candidates[i] for i in left], left_existing):
        members = [left[p] for p in positions]
        grouped.update(members)
        result.groups.append((t, [drafts[i] for i in members]))

    # 3) Lo que el banco tiene y yo no: ⭐ o ❓.
    for i in left:
        if i not in grouped:
            classifier.place(drafts[i], result)

    # 4) Lo que yo anoté con este medio, dentro del periodo, y el banco no tiene.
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
    """Las fechas entre las que hay que buscar duplicados: el periodo del PDF ±3 días.

    Una compra puede ser anterior al periodo: la tarjeta la cobra en el ciclo en que la procesa."""
    margin = dt.timedelta(days=duplicates.MAX_DAYS)
    return min(statement.start, *(ln.date for ln in statement.lines)) - margin, statement.end + margin
