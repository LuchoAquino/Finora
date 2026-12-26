"""Lo que el bot escribe en Google Sheets (sin llamar a Google)."""

import datetime as dt
import uuid
from decimal import Decimal

from finora.sheets import billing_cycle, localize, sheet_id_from, to_row

LINK = "https://docs.google.com/spreadsheets/d/1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-abcd/edit#gid=0"


def test_sheet_id_from_link_or_bare_id():
    assert sheet_id_from(LINK) == "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-abcd"
    assert sheet_id_from("1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-abcd") == "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-abcd"
    assert sheet_id_from("hola") is None
    assert sheet_id_from("") is None


def test_billing_cycle_text_like_notion():
    assert billing_cycle(dt.date(2026, 9, 10)) == "ago–sep 2026"
    assert billing_cycle(dt.date(2026, 1, 9)) == "dic 2025–ene 2026"  # cruza el año
    assert billing_cycle(None) == ""


def test_row_matches_notion_columns():
    tx = uuid.uuid4()
    row = to_row("Lidl", Decimal("-14.60"), "Groceries", dt.date(2026, 12, 21), "EUR", "N26", None, tx)
    # Expense · Amount · Category · Date (número de serie) · Currency · Method · Billing cycle · id
    assert row == ["Lidl", -14.6, "Groceries", 46377, "EUR", "N26", "", str(tx)]
    assert to_row("Taxi", Decimal("-5"), "Transport", dt.date(2026, 1, 1), "PEN", None, None, tx)[5] == ""


def test_localize_formulas_for_comma_decimal_sheets():
    formula = '=QUERY(Movimientos!A1:L,"select J, sum(I) where K = false",1)'
    assert localize(formula, semicolons=False) == formula
    # Las comas de los argumentos cambian; las del texto de la consulta, no.
    assert localize(formula, semicolons=True) == '=QUERY(Movimientos!A1:L;"select J, sum(I) where K = false";1)'
    assert localize('=IF(A1="a,b",1,0)', semicolons=True) == '=IF(A1="a,b";1;0)'
    assert localize('={"EUR";ARRAYFORMULA(IF(A2:A="",,B2:B))}', semicolons=True) == (
        '={"EUR";ARRAYFORMULA(IF(A2:A="";;B2:B))}'
    )


def test_connect_command_messages(monkeypatch):
    """/conectar sin link → instrucciones con el correo; sin acceso → pide compartirlo. Sin Google ni base."""
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from finora import sheets
    from finora.bot import handlers

    async def no_access(*args, **kwargs):
        raise sheets.SheetAccessError("403")

    monkeypatch.setattr(handlers, "allowed", lambda uid: True)
    monkeypatch.setattr(
        handlers.sheets, "service_account", lambda settings: {"client_email": "bot@demo.iam.gserviceaccount.com"}
    )
    monkeypatch.setattr(handlers.sheets_sync, "sync_user", no_access)
    said: list[str] = []
    msg = SimpleNamespace(
        from_user=SimpleNamespace(id=1),
        chat=SimpleNamespace(id=1),
        bot=SimpleNamespace(send_chat_action=AsyncMock()),
        answer=AsyncMock(side_effect=lambda text, **kw: said.append(text)),
    )
    asyncio.run(handlers.connect_sheet(msg, SimpleNamespace(args=None)))
    asyncio.run(handlers.connect_sheet(msg, SimpleNamespace(args=LINK)))
    assert "Compártelo como <b>Editor</b>" in said[0] and "bot@demo.iam.gserviceaccount.com" in said[0]
    assert said[1].startswith("🔒 No puedo abrir ese Sheet")


def test_sync_is_debounced(monkeypatch):
    """Varios cambios seguidos (un lote de un PDF, varias tarjetas) → UNA sola escritura en el Sheet."""
    import asyncio

    from finora import sheets_sync

    calls: list[int] = []

    async def fake_sync(user_id, *args, **kwargs):
        calls.append(user_id)
        return 1

    monkeypatch.setattr(sheets_sync, "sync_user", fake_sync)
    monkeypatch.setattr(sheets_sync, "DELAY_SECONDS", 0.05)

    async def scenario():
        for _ in range(5):
            sheets_sync.schedule(7)
            await asyncio.sleep(0.01)
        sheets_sync.schedule(8)
        await asyncio.sleep(0.2)

    asyncio.run(scenario())
    assert sorted(calls) == [7, 8]


def test_service_account_from_env_or_file(tmp_path):
    """En Render llega en base64 por una variable; en mi PC, como archivo. Sin ninguna: None."""
    import base64
    import json

    from finora.config import Settings
    from finora.sheets import service_account

    info = {"client_email": "bot@demo.iam.gserviceaccount.com"}
    path = tmp_path / "cuenta.json"
    settings = Settings(_env_file=None, google_service_account_file=path)
    assert service_account(settings) is None
    path.write_text(json.dumps(info))
    assert service_account(settings) == info
    encoded = base64.b64encode(json.dumps(info).encode()).decode()
    settings = Settings(
        _env_file=None, google_service_account_file=tmp_path / "no", google_service_account_base64=encoded
    )
    assert service_account(settings) == info
