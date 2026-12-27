"""Google Sheets: the view of my transactions, with the same columns as Notion.

**Postgres is the truth and the Sheet is a view.** The bot rewrites the whole Transactions tab on
every sync, instead of editing row by row. It is ~700 rows in a single API call, and the Sheet never
drifts: if something breaks, the next sync fixes it.

Tabs (the bot creates them in any empty Sheet you share with it):

    Transactions       the bot         Expense · Amount · Category · Date · Currency · Method of payment ·
                                       Billing cycle · id  (+ hidden helper columns with formulas)
    Summary            formulas        spending and income per month, and spending per month and category, in EUR
    By payment method  formulas        net logged per method and currency, and spending per month and method
    Config             formulas + bot  GOOGLEFINANCE rates (PEN→EUR, USD→EUR) and transfer categories

Transfers between my own accounts ("Own transfer", "Credit card payments") count neither as spending
nor as income: the list is in Config and the formulas exclude them.

This module is synchronous (gspread). The bot calls it with `asyncio.to_thread` (see sheets_sync.py).
"""

import base64
import datetime as dt
import json
import re
from collections.abc import Sequence
from decimal import Decimal

from finora.config import Settings

MOVES, SUMMARY, METHODS, CONFIG = "Transactions", "Summary", "By payment method", "Config"
# The bot used to be in Spanish: Sheets connected back then get their tabs renamed, not duplicated.
OLD_TITLES = {"Movimientos": MOVES, "Resumen": SUMMARY, "Por medio de pago": METHODS}
HEADER = ["Expense", "Amount", "Category", "Date", "Currency", "Method of payment", "Billing cycle", "id"]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
EPOCH = dt.date(1899, 12, 30)  # day 0 for dates in Sheets (and in Excel)

# Helper columns of Transactions (I:L), one formula per column in row 1 that fills the whole column
# (ARRAYFORMULA). They are written with commas between arguments; if the Sheet uses a language with
# decimal commas (my test Sheet is in fr_FR), `localize` turns them into semicolons.
HELPERS = [
    # I: the amount in EUR, with the rate from Config
    '={"EUR";ARRAYFORMULA(IF(A2:A="",,B2:B*IFERROR(VLOOKUP(E2:E,Config!A2:B4,2,FALSE),0)))}',
    # J: the month, "2026-12"
    '={"Month";ARRAYFORMULA(IF(A2:A="",,YEAR(D2:D)&"-"&TEXT(MONTH(D2:D),"00")))}',
    # K: is it a transfer between my accounts? (category listed in Config)
    '={"Transfer";ARRAYFORMULA(IF(A2:A="",,COUNTIF(Config!D2:D,C2:C)>0))}',
    # L: spending or income
    '={"Type";ARRAYFORMULA(IF(A2:A="",,IF(B2:B<0,"Spending","Income")))}',
]

SUMMARY_CELLS = {
    "A1": "Summary in EUR (transfers between my accounts excluded). Calculated by formulas: do not edit.",
    "A3": '=QUERY(Transactions!A1:L,"select J, sum(I) where K = false group by J pivot L order by J desc '
    "label J 'Month'\",1)",
    "E3": '=QUERY(Transactions!A1:L,"select J, sum(I) where K = false and I < 0 group by J pivot C '
    "order by J desc label J 'Spending by category'\",1)",
}
METHODS_CELLS = {
    "A1": "Sum of what was logged per payment method and currency (not the bank balance: no opening balance).",
    "A3": "=QUERY(Transactions!A1:L,\"select F, sum(B) where A is not null group by F pivot E label F 'Method'\",1)",
    "A15": "Spending per month and payment method, in EUR (transfers excluded)",
    "A16": '=QUERY(Transactions!A1:L,"select J, sum(I) where K = false and I < 0 group by J pivot F '
    "order by J desc label J 'Month'\",1)",
}


def localize(formula: str, semicolons: bool) -> str:
    """Changes "," to ";" between arguments, without touching what is inside quotes.

    The API reads formulas in the Sheet's language: in French or Spanish, `=IF(1=1,"a","b")` gives
    #ERROR! and it has to be `=IF(1=1;"a";"b")`. Commas inside a text ("select J, sum(I)") stay.
    Escaped double quotes ("") open and close: the state ends up right anyway.
    """
    if not semicolons:
        return formula
    out, in_string = [], False
    for ch in formula:
        if ch == '"':
            in_string = not in_string
        out.append(";" if ch == "," and not in_string else ch)
    return "".join(out)


class SheetAccessError(Exception):
    """I can't open or write to the Sheet: almost always, it hasn't been shared with the service account."""


def sheet_id_from(text: str) -> str | None:
    """The id in a "https://docs.google.com/spreadsheets/d/<id>/edit…" link (or the bare id)."""
    if m := re.search(r"/spreadsheets/d/([A-Za-z0-9_-]{20,})", text):
        return m[1]
    text = text.strip()
    return text if re.fullmatch(r"[A-Za-z0-9_-]{30,}", text) else None


def service_account(settings: Settings) -> dict | None:
    """The Google service account: from the base64 variable (Render) or from the JSON file (my PC)."""
    if settings.google_service_account_base64:
        return json.loads(base64.b64decode(settings.google_service_account_base64.get_secret_value()))
    if settings.google_service_account_file.exists():
        return json.loads(settings.google_service_account_file.read_text())
    return None


def billing_cycle(closing: dt.date | None) -> str:
    """The card's closing date → the text used in Notion: 10/09/2026 → "Aug–Sep 2026"."""
    if closing is None:
        return ""
    prev_year, prev_month = (closing.year - 1, 12) if closing.month == 1 else (closing.year, closing.month - 1)
    this = MONTHS[closing.month - 1]
    if prev_year == closing.year:
        return f"{MONTHS[prev_month - 1]}–{this} {closing.year}"
    return f"{MONTHS[prev_month - 1]} {prev_year}–{this} {closing.year}"


def to_row(
    description: str,
    amount: Decimal,
    category: str,
    date: dt.date,
    currency: str,
    method: str | None,
    closing: dt.date | None,
    tx_id: object,
) -> list:
    """One row of Transactions. The date is a serial number (shown with a date format), so it doesn't
    depend on the Sheet's language ("12/01" is 12 January in France and 1 December in the US)."""
    return [
        description,
        float(amount),
        category,
        (date - EPOCH).days,
        currency,
        method or "",
        billing_cycle(closing),
        str(tx_id),
    ]


# ── With the API (gspread) ─────────────────────────────────────────────────────────────


def open_sheet(settings: Settings, sheet_id: str):
    import gspread

    client = gspread.service_account_from_dict(service_account(settings))
    try:
        return client.open_by_key(sheet_id)
    except (gspread.exceptions.SpreadsheetNotFound, gspread.exceptions.APIError, PermissionError) as e:
        raise SheetAccessError(str(e)) from e


def _tab(spreadsheet, title: str, rows: int = 100, cols: int = 26):
    import gspread

    try:
        return spreadsheet.worksheet(title)
    except gspread.WorksheetNotFound:
        return spreadsheet.add_worksheet(title, rows=rows, cols=cols)


def _needs_semicolons(config) -> bool:
    """Tries a formula with commas in a free cell of Config: if it fails, the Sheet uses semicolons."""
    config.update([["=IF(1=1,1,0)"]], "F1", value_input_option="USER_ENTERED")
    result = config.acell("F1").value
    config.batch_clear(["F1"])
    return result != "1"


def needs_setup(spreadsheet) -> bool:
    """A Sheet connected when the tabs were in Spanish: it has to be set up again before writing."""
    return MOVES not in {tab.title for tab in spreadsheet.worksheets()}


def setup(spreadsheet, transfer_categories: Sequence[str]) -> None:
    """Creates (or repairs) the 4 tabs with their headers, formulas and formats. It can be repeated."""
    tabs = spreadsheet.worksheets()
    titles = {tab.title for tab in tabs}
    for tab in tabs:
        if (new := OLD_TITLES.get(tab.title)) and new not in titles:
            tab.update_title(new)
    # A new Sheet comes with one empty tab ("Sheet1", "Hoja 1"…): I use it for Transactions.
    if len(tabs) == 1 and tabs[0].title not in (MOVES, SUMMARY, METHODS, CONFIG) and not any(tabs[0].get("A1:B2")):
        tabs[0].update_title(MOVES)
    moves = _tab(spreadsheet, MOVES, rows=1000, cols=12)
    summary, methods, config = _tab(spreadsheet, SUMMARY), _tab(spreadsheet, METHODS), _tab(spreadsheet, CONFIG)
    semicolons = _needs_semicolons(config)

    def f(value):
        return localize(value, semicolons) if isinstance(value, str) and value.startswith("=") else value

    config.batch_clear(["A1:F"])
    config.update(
        [
            ["Currency", "→ EUR", "", "Transfer categories (not spending)"],
            ["PEN", '=GOOGLEFINANCE("CURRENCY:PENEUR")'],
            ["USD", '=GOOGLEFINANCE("CURRENCY:USDEUR")'],
            ["EUR", 1],
        ],
        "A1:D4",
        value_input_option="USER_ENTERED",
    )
    config.update([[c] for c in transfer_categories], f"D2:D{len(transfer_categories) + 1}")

    moves.update([HEADER], "A1:H1")
    moves.update([[f(h) for h in HELPERS]], "I1:L1", value_input_option="USER_ENTERED")
    summary.batch_clear(["A1:Z200"])
    methods.batch_clear(["A1:Z200"])
    for ws, cells in ((summary, SUMMARY_CELLS), (methods, METHODS_CELLS)):
        for cell, value in cells.items():
            ws.update([[f(value)]], cell, value_input_option="USER_ENTERED")

    def number_format(ws, start_col, end_col, kind, pattern):
        return {
            "repeatCell": {
                "range": {
                    "sheetId": ws.id,
                    "startRowIndex": 1,
                    "startColumnIndex": start_col,
                    "endColumnIndex": end_col,
                },
                "cell": {"userEnteredFormat": {"numberFormat": {"type": kind, "pattern": pattern}}},
                "fields": "userEnteredFormat.numberFormat",
            }
        }

    bold_header = [
        {
            "repeatCell": {
                "range": {"sheetId": ws.id, "startRowIndex": 0, "endRowIndex": 1},
                "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                "fields": "userEnteredFormat.textFormat.bold",
            }
        }
        for ws in (moves, config)
    ]
    spreadsheet.batch_update(
        {
            "requests": [
                *bold_header,
                {
                    "updateSheetProperties": {
                        "properties": {"sheetId": moves.id, "gridProperties": {"frozenRowCount": 1}},
                        "fields": "gridProperties.frozenRowCount",
                    }
                },
                number_format(moves, 1, 2, "NUMBER", "#,##0.00"),  # Amount
                number_format(moves, 3, 4, "DATE", "dd/mm/yyyy"),  # Date
                number_format(moves, 8, 9, "NUMBER", "#,##0.00"),  # EUR
                # The summaries: 2 decimals (converting to EUR gives things like −850.6146116).
                number_format(summary, 1, 26, "NUMBER", "#,##0.00"),
                number_format(methods, 1, 26, "NUMBER", "#,##0.00"),
                # Hidden: the id (for the machine) and the formulas' helper columns.
                {
                    "updateDimensionProperties": {
                        "range": {"sheetId": moves.id, "dimension": "COLUMNS", "startIndex": 7, "endIndex": 12},
                        "properties": {"hiddenByUser": True},
                        "fields": "hiddenByUser",
                    }
                },
                {
                    "updateDimensionProperties": {
                        "range": {"sheetId": moves.id, "dimension": "COLUMNS", "startIndex": 0, "endIndex": 1},
                        "properties": {"pixelSize": 260},
                        "fields": "pixelSize",
                    }
                },
                {
                    "updateDimensionProperties": {
                        "range": {"sheetId": moves.id, "dimension": "COLUMNS", "startIndex": 2, "endIndex": 3},
                        "properties": {"pixelSize": 170},
                        "fields": "pixelSize",
                    }
                },
            ]
        }
    )


def write_movements(spreadsheet, rows: list[list]) -> None:
    """Rewrites the data in Transactions (A:H). The formula columns (I:L) are not touched."""
    moves = spreadsheet.worksheet(MOVES)
    needed = len(rows) + 100
    if moves.row_count < needed:
        moves.resize(rows=needed)
    moves.batch_clear([f"A2:H{moves.row_count}"])
    if rows:
        # RAW: the text is stored as is. A description that starts with "=" never becomes a formula.
        moves.update(rows, f"A2:H{len(rows) + 1}", value_input_option="RAW")
