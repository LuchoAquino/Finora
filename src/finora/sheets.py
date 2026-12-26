"""Google Sheets: la vista de mis movimientos, con las mismas columnas que Notion.

**Postgres es la verdad y el Sheet es una vista.** El bot reescribe la pestaña Movimientos
completa en cada sincronización, en vez de editar fila por fila. Son ~700 filas, una sola
llamada a la API, y así el Sheet nunca se desincroniza: si algo se rompe, la próxima
sincronización lo arregla.

Pestañas (las crea el bot en cualquier Sheet vacío que le compartas):

    Movimientos        el bot          Expense · Amount · Category · Date · Currency · Method of payment ·
                                       Billing cycle · id  (+ columnas auxiliares ocultas con fórmulas)
    Resumen            fórmulas        gasto e ingreso por mes, y gasto por mes y categoría, en EUR
    Por medio de pago  fórmulas        neto anotado por medio y moneda, y gasto por mes y medio
    Config             fórmulas + bot  tasas GOOGLEFINANCE (PEN→EUR, USD→EUR) y categorías de transferencia

Las transferencias entre mis cuentas ("Abono -> Tarjeta", "Credit card payments") no cuentan
como gasto ni ingreso: la lista está en Config y las fórmulas las excluyen.

Este módulo es síncrono (gspread). El bot lo llama con `asyncio.to_thread` (ver sheets_sync.py).
"""

import base64
import datetime as dt
import json
import re
from collections.abc import Sequence
from decimal import Decimal

from finora.config import Settings

MOVES, SUMMARY, METHODS, CONFIG = "Movimientos", "Resumen", "Por medio de pago", "Config"
HEADER = ["Expense", "Amount", "Category", "Date", "Currency", "Method of payment", "Billing cycle", "id"]
MONTHS = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]
EPOCH = dt.date(1899, 12, 30)  # el día 0 de las fechas de Sheets (y de Excel)

# Columnas auxiliares de Movimientos (I:L), una fórmula por columna en la fila 1 que llena toda la
# columna (ARRAYFORMULA). Se escriben con coma entre argumentos; si el Sheet está en un idioma con
# coma decimal (mi Sheet de prueba está en fr_FR), `localize` las pasa a punto y coma.
HELPERS = [
    # I: el monto en EUR, con la tasa de Config
    '={"EUR";ARRAYFORMULA(IF(A2:A="",,B2:B*IFERROR(VLOOKUP(E2:E,Config!A2:B4,2,FALSE),0)))}',
    # J: el mes, "2026-12"
    '={"Mes";ARRAYFORMULA(IF(A2:A="",,YEAR(D2:D)&"-"&TEXT(MONTH(D2:D),"00")))}',
    # K: ¿es una transferencia entre mis cuentas? (categoría listada en Config)
    '={"Transferencia";ARRAYFORMULA(IF(A2:A="",,COUNTIF(Config!D2:D,C2:C)>0))}',
    # L: gasto o ingreso
    '={"Tipo";ARRAYFORMULA(IF(A2:A="",,IF(B2:B<0,"Gasto","Ingreso")))}',
]

SUMMARY_CELLS = {
    "A1": "Resumen en EUR (sin transferencias entre mis cuentas). Lo calculan las fórmulas: no editar.",
    "A3": '=QUERY(Movimientos!A1:L,"select J, sum(I) where K = false group by J pivot L order by J desc '
    "label J 'Mes'\",1)",
    "E3": '=QUERY(Movimientos!A1:L,"select J, sum(I) where K = false and I < 0 group by J pivot C '
    "order by J desc label J 'Gasto por categoría'\",1)",
}
METHODS_CELLS = {
    "A1": "Suma de lo anotado por medio de pago y moneda (no es el saldo del banco: no incluye el saldo inicial).",
    "A3": "=QUERY(Movimientos!A1:L,\"select F, sum(B) where A is not null group by F pivot E label F 'Medio'\",1)",
    "A15": "Gasto por mes y medio de pago, en EUR (sin transferencias)",
    "A16": '=QUERY(Movimientos!A1:L,"select J, sum(I) where K = false and I < 0 group by J pivot F '
    "order by J desc label J 'Mes'\",1)",
}


def localize(formula: str, semicolons: bool) -> str:
    """Cambia "," por ";" entre argumentos, sin tocar lo que va entre comillas.

    La API lee las fórmulas en el idioma del Sheet: en francés o español, `=IF(1=1,"a","b")` da
    #ERROR! y hay que escribir `=IF(1=1;"a";"b")`. Las comas dentro de un texto ("select J, sum(I)")
    se quedan. Las comillas dobles escapadas ("") abren y cierran: el estado queda bien igual.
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
    """No puedo abrir o escribir el Sheet: casi siempre, falta compartirlo con la cuenta de servicio."""


def sheet_id_from(text: str) -> str | None:
    """El id de un link "https://docs.google.com/spreadsheets/d/<id>/edit…" (o el id suelto)."""
    if m := re.search(r"/spreadsheets/d/([A-Za-z0-9_-]{20,})", text):
        return m[1]
    text = text.strip()
    return text if re.fullmatch(r"[A-Za-z0-9_-]{30,}", text) else None


def service_account(settings: Settings) -> dict | None:
    """La cuenta de servicio de Google: de la variable en base64 (Render) o del archivo JSON (mi PC)."""
    if settings.google_service_account_base64:
        return json.loads(base64.b64decode(settings.google_service_account_base64.get_secret_value()))
    if settings.google_service_account_file.exists():
        return json.loads(settings.google_service_account_file.read_text())
    return None


def billing_cycle(closing: dt.date | None) -> str:
    """Fecha de cierre de la tarjeta → el texto de Notion: 10/09/2026 → "ago–sep 2026"."""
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
    """Una fila de Movimientos. La fecha va como número de serie (se muestra con formato de fecha):
    así no depende del idioma del Sheet ("12/01" es 12 de enero en Francia y 1 de diciembre en EE. UU.)."""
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


# ── Con la API (gspread) ───────────────────────────────────────────────────────────────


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
    """Prueba una fórmula con coma en una celda libre de Config: si da error, el Sheet usa punto y coma."""
    config.update([["=IF(1=1,1,0)"]], "F1", value_input_option="USER_ENTERED")
    result = config.acell("F1").value
    config.batch_clear(["F1"])
    return result != "1"


def setup(spreadsheet, transfer_categories: Sequence[str]) -> None:
    """Crea (o repara) las 4 pestañas con sus encabezados, fórmulas y formato. Se puede repetir."""
    tabs = spreadsheet.worksheets()
    # Un Sheet recién creado trae una pestaña vacía ("Hoja 1", "Sheet1"…): la uso para Movimientos.
    if len(tabs) == 1 and tabs[0].title not in (MOVES, SUMMARY, METHODS, CONFIG) and not tabs[0].get("A1:B2"):
        tabs[0].update_title(MOVES)
    moves = _tab(spreadsheet, MOVES, rows=1000, cols=12)
    summary, methods, config = _tab(spreadsheet, SUMMARY), _tab(spreadsheet, METHODS), _tab(spreadsheet, CONFIG)
    semicolons = _needs_semicolons(config)

    def f(value):
        return localize(value, semicolons) if isinstance(value, str) and value.startswith("=") else value

    config.batch_clear(["A1:F"])
    config.update(
        [
            ["Moneda", "→ EUR", "", "Categorías de transferencia (no son gasto)"],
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
                # Los resúmenes: 2 decimales (la conversión a EUR da cosas como −850,6146116).
                number_format(summary, 1, 26, "NUMBER", "#,##0.00"),
                number_format(methods, 1, 26, "NUMBER", "#,##0.00"),
                # Ocultas: el id (para la máquina) y las auxiliares de las fórmulas.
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
    """Reescribe los datos de Movimientos (A:H). Las columnas de fórmulas (I:L) no se tocan."""
    moves = spreadsheet.worksheet(MOVES)
    needed = len(rows) + 100
    if moves.row_count < needed:
        moves.resize(rows=needed)
    moves.batch_clear([f"A2:H{moves.row_count}"])
    if rows:
        # RAW: el texto se guarda tal cual. Una descripción que empiece con "=" nunca se vuelve fórmula.
        moves.update(rows, f"A2:H{len(rows) + 1}", value_input_option="RAW")
