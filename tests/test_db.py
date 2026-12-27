"""Tests against a real Postgres (the `finora_test` database in the local Docker; never `finora`).

They are skipped if Postgres is not running (`make up`).
"""

import asyncio
import datetime as dt
import io
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import psycopg
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from finora import repository
from finora.bot.handlers import _to_transactions
from finora.db.models import Base, Category, PaymentMethod, Transaction
from finora.importers.notion import import_into_db
from finora.parsing import Draft

ADMIN_URL = "postgresql://finora:finora@localhost:5434/finora"
TEST_URL = "postgresql+psycopg://finora:finora@localhost:5434/finora_test"
USER = 111

CSV = """﻿Expense,Amount,Billing cycle,Category,Currency,Date,Method of payment
Lidl,-14.60,,Food & Drinks (https://app.notion.com/p/x),EUR,"September 12, 2026",N26
BNP → N26,-10.00,,Abono -> Tarjeta (https://app.notion.com/p/y),EUR,"November 12, 2026",BNP Paribas
BNP→ N26,10.00,,Abono -> Tarjeta (https://app.notion.com/p/y),EUR,"November 11, 2026",N26
Google One,-2.20,August and September,Subscription (https://app.notion.com/p/z),USD,"August 25, 2026",Credit Card
"""


@pytest.fixture(scope="module", autouse=True)
def database():
    try:
        with psycopg.connect(ADMIN_URL, autocommit=True, connect_timeout=2) as conn:
            if not conn.execute("SELECT 1 FROM pg_database WHERE datname = 'finora_test'").fetchone():
                conn.execute("CREATE DATABASE finora_test")
    except psycopg.OperationalError:
        pytest.skip("local Postgres not available (make up)")


def run(coro_fn):
    """Creates a clean schema and runs `coro_fn(session_factory)`."""

    async def go():
        engine = create_async_engine(TEST_URL)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
        try:
            return await coro_fn(async_sessionmaker(engine, expire_on_commit=False))
        finally:
            await engine.dispose()

    return asyncio.run(go())


def test_import_notion(tmp_path: Path):
    csv_path = tmp_path / "notion.csv"
    csv_path.write_text(CSV, encoding="utf-8")

    async def scenario(factory):
        async with factory() as s, s.begin():
            summary = await import_into_db(s, USER, csv_path)
        async with factory() as s:
            txs = {t.description: t for t in await s.scalars(select(Transaction))}
            visa = await s.scalar(select(PaymentMethod).where(PaymentMethod.name == "BCP Credit"))
            transfer_cat = await s.scalar(select(Category).where(Category.name == "Own transfer"))
        async with factory() as s, s.begin():
            with pytest.raises(FileExistsError):
                await import_into_db(s, USER, csv_path)
        return summary, txs, visa, transfer_cat

    summary, txs, visa, transfer_cat = run(scenario)
    assert summary["transactions"] == 4
    assert summary["paired transfers"] == 1
    assert txs["BNP → N26"].transfer_id == txs["BNP→ N26"].transfer_id is not None
    assert txs["Lidl"].transfer_id is None
    assert transfer_cat.is_transfer
    # "Credit Card" is renamed and its cycle calculated: purchase on 25/08/2026 → closes on 10/09/2026.
    assert (visa.default_currency, visa.statement_day) == ("USD", 10)
    assert txs["Google One"].statement_date == dt.date(2026, 9, 10)


def test_save_transfer_and_undo():
    draft = Draft(
        description="BNP Paribas → N26",
        amount=Decimal("10.00"),
        currency="EUR",
        date=dt.date(2026, 12, 21),
        kind="transfer",
        payment_method="BNP Paribas",
        to_payment_method="N26",
    )

    async def scenario(factory):
        async with factory() as s, s.begin():
            await repository.ensure_user(s, USER)
            for name in ("BNP Paribas", "N26"):
                await repository.get_or_create_payment_method(s, USER, name, "EUR")
            cat = await repository.get_or_create_category(s, USER, "Own transfer", True)
            methods = {m.name: m for m in await repository.payment_methods(s, USER)}
            s.add_all(_to_transactions(draft, USER, cat.id, methods))
        async with factory() as s:
            legs = list(await s.scalars(select(Transaction).order_by(Transaction.amount)))
        async with factory() as s, s.begin():
            deleted = await repository.delete_last(s, USER)
        async with factory() as s:
            left = await s.scalar(select(func.count()).select_from(Transaction))
        return legs, deleted, left

    legs, deleted, left = run(scenario)
    assert [leg.amount for leg in legs] == [Decimal("-10.00"), Decimal("10.00")]
    assert legs[0].transfer_id == legs[1].transfer_id
    assert len(deleted) == 2 and left == 0  # /undo deletes both legs


def test_new_user_gets_defaults():
    async def scenario(factory):
        async with factory() as s, s.begin():
            await repository.ensure_user(s, USER)
            await repository.ensure_user(s, USER)  # idempotent
        async with factory() as s:
            return await repository.categories(s, USER), await repository.payment_methods(s, USER)

    cats, methods = run(scenario)
    assert len(cats) == len(repository.DEFAULT_CATEGORIES)
    assert [m.name for m in methods] == ["Cash"]


def test_photo_draft_keeps_file_hash_and_card_last4():
    async def scenario(factory):
        async with factory() as s, s.begin():
            await repository.ensure_user(s, USER)
            await repository.save_payment_method(s, USER, "BNP Paribas", "EUR", "4821")
            await repository.save_payment_method(s, USER, "BNP Paribas", "EUR")  # no digits: they are kept
            groceries = await repository.get_or_create_category(s, USER, "Groceries")
            methods = {m.name: m for m in await repository.payment_methods(s, USER)}
            draft = Draft(
                "Lidl",
                Decimal("7.72"),
                "EUR",
                dt.date(2026, 12, 15),
                payment_method="BNP Paribas",
                source="photo",
                file_hash="f" * 64,
            )
            s.add_all(_to_transactions(draft, USER, groceries.id, methods))
        async with factory() as s:
            return methods["BNP Paribas"].card_last4, await s.scalar(select(Transaction))

    last4, tx = run(scenario)
    assert last4 == "4821"
    assert (tx.source, tx.file_hash, tx.amount) == ("photo", "f" * 64, Decimal("-7.72"))


# ── The whole path of a PDF in the bot, with fake Telegram messages ──────────────────────

BNP_PDF = Path("data/private/samples/bnp/ESTADO-CUENTA-BNP.pdf")


class FakeMessage:
    """The bare minimum of aiogram.Message that the handlers use: answer, edit and download."""

    def __init__(self, chat: list, user_id: int, files: dict, text: str = "", document=None):
        self.chat_log, self.files = chat, files
        self.from_user, self.chat = SimpleNamespace(id=user_id), SimpleNamespace(id=1)
        self.text = self.html_text = text
        self.document, self.caption, self.reply_markup = document, None, None
        self.bot = SimpleNamespace(download=self._download, send_chat_action=AsyncMock())

    async def _download(self, file_id):
        return io.BytesIO(self.files[file_id])

    async def answer(self, text, reply_markup=None):
        sent = FakeMessage(self.chat_log, 0, self.files, text)
        sent.reply_markup = reply_markup
        self.chat_log.append(sent)
        return sent

    async def edit_text(self, text, reply_markup=None):
        self.text = self.html_text = text
        self.reply_markup = reply_markup

    async def edit_reply_markup(self, reply_markup=None):
        self.reply_markup = reply_markup


async def press(message: FakeMessage, label: str) -> None:
    """Taps the button whose text starts with `label`, as Telegram would."""
    from finora.bot import handlers

    data = next(
        b.callback_data for row in message.reply_markup.inline_keyboard for b in row if b.text.startswith(label)
    )
    handler = {
        "si": handlers.on_import_report,
        "sd": handlers.on_import_duplicates,
        "sg": handlers.on_import_groups,
        "sh": handlers.on_import_group_one,
        "sw": handlers.on_import_duplicate_one,
        "ss": handlers.on_import_starred,
        "c": handlers.on_category,
        "fc": handlers.on_photo_pick_currency,
        "fu": handlers.on_photo_currency,
        "fo": handlers.on_photo_ok,
    }[data.split("|")[0]]
    await handler(SimpleNamespace(data=data, from_user=SimpleNamespace(id=USER), message=message, answer=AsyncMock()))


def test_pdf_import_flow(monkeypatch):
    if not BNP_PDF.exists():
        pytest.skip("private sample not available")
    from finora.bot import handlers, pending
    from finora.config import get_settings

    monkeypatch.setattr(handlers, "allowed", lambda uid: True)
    syncs: list[int] = []  # the Sheet isn't touched in tests: only how many times a sync is requested
    monkeypatch.setattr(handlers.sheets_sync, "schedule", syncs.append)
    no_names = get_settings().model_copy(update={"own_names": ""})  # the test doesn't depend on my .env
    monkeypatch.setattr(handlers, "get_settings", lambda: no_names)
    files = {"pdf": BNP_PDF.read_bytes()}
    document = SimpleNamespace(file_id="pdf", file_size=len(files["pdf"]), mime_type="application/pdf")

    async def count(factory):
        async with factory() as s:
            return await s.scalar(select(func.count()).select_from(Transaction))

    async def scenario(factory):
        monkeypatch.setattr(handlers, "session", lambda: factory())
        monkeypatch.setattr(pending, "_session", lambda: factory())  # drafts go to the test database
        chat: list[FakeMessage] = []
        user_msg = FakeMessage(chat, USER, files, document=document)

        # Check only: the report and nothing else.
        await handlers.on_pdf(user_msg)
        report = chat[0]
        assert "BNP Paribas" in report.text and "✅ 0 match" in report.text and "➕ " in report.text
        await press(report, "👍 Done")
        assert "I saved nothing" in chat[-1].text and await count(factory) == 0
        assert syncs == []  # a check changes nothing: there is nothing to sync

        # 1st import: empty database → nothing repeated; fees get their ⭐ from a rule and are saved in a batch.
        chat.clear()
        await handlers.on_pdf(user_msg)
        await press(chat[0], "➕ Import the")
        stage = chat[1]
        assert stage.text.startswith("⭐") and "Bank fees" in stage.text
        await press(stage, "✅ Save")
        saved = await count(factory)
        assert saved > 0 and f"saved {saved}" in chat[2].text
        cards = chat[3:]
        assert cards and all("Category?" in c.text for c in cards)  # the ❓, one by one
        await press(cards[0], "Groceries")
        assert "✅ Saved" in cards[0].text and await count(factory) == saved + 1

        # 2nd time, the same PDF: a warning about the repeated file, and everything saved comes out as 🔁.
        chat.clear()
        await handlers.on_pdf(user_msg)
        assert "You already imported this file" in chat[0].text and f"✅ {saved + 1} match" in chat[0].text
        await press(chat[0], "➕ Import")
        dups = chat[1]
        assert f"{saved + 1} transactions look already logged" in dups.text
        await press(dups, "🔍 Review one by one")
        assert dups.text.startswith(f"🔁 <b>1 of {saved + 1}</b>")
        await press(dups, "✅ It's the same")
        assert dups.text.startswith(f"🔁 <b>2 of {saved + 1}</b>")
        await press(dups, "⏩ The rest")
        assert f"{saved + 1} already logged" in dups.text
        assert "saved 0" in chat[2].text and await count(factory) == saved + 1

        # A text that repeats a saved transaction: the bot asks before saving it.
        async with factory() as s:
            old = await s.scalar(select(Transaction).where(Transaction.source == "pdf").limit(1))
        twin = Draft("Fee", abs(old.amount), "EUR", old.date, payment_method="BNP Paribas", source="text")
        pid = await handlers.pending.add(USER, twin)
        card_msg = FakeMessage(chat, 0, files)
        card_msg.reply_markup = handlers._category_markup(pid, twin, *await _cats_and_suggester(factory))
        await press(card_msg, "Groceries")
        assert "looks already logged" in card_msg.text and await count(factory) == saved + 1
        await press(card_msg, "➕ It's another")
        assert "✅ Saved" in card_msg.text and await count(factory) == saved + 2

        # /undo: first the last one saved on its own, then the PDF's whole batch.
        await handlers.undo(user_msg)
        await handlers.undo(user_msg)
        assert await count(factory) == saved
        await handlers.undo(user_msg)
        assert "Deleted" in chat[-1].text and await count(factory) == 0
        # One sync per change: ⭐ batch, card, the "it's another" text and 3 /undo.
        assert syncs == [USER] * 6

    run(scenario)


async def _cats_and_suggester(factory):
    from finora.categorize import CategorySuggester

    async with factory() as s:
        cats = await repository.categories(s, USER)
        return cats, CategorySuggester(await repository.category_history(s, USER))


def test_photo_currency_can_be_corrected_and_repeated_rows_are_noticed(monkeypatch):
    """Two screenshots share a row and the AI reads the first one in soles: I fix it with one tap. If I
    don't, the second one still warns, although the currency is different."""
    from finora.bot import handlers, pending, ui

    syncs: list[int] = []
    monkeypatch.setattr(handlers.sheets_sync, "schedule", syncs.append)
    day = dt.date(2026, 12, 23)

    def screenshot(currency):
        return [
            Draft(
                name,
                Decimal(amount),
                currency,
                day,
                payment_method="BCP Credit",
                source="photo",
                currency_explicit=True,
            )
            for name, amount in (("Cafe Sol", "12.00"), ("Bus", "8.50"))
        ]

    async def scenario(factory):
        monkeypatch.setattr(handlers, "session", lambda: factory())
        monkeypatch.setattr(pending, "_session", lambda: factory())
        async with factory() as s, s.begin():
            await repository.ensure_user(s, USER)
            await repository.save_payment_method(s, USER, "BCP Credit", "USD")
            await repository.save_payment_method(s, USER, "N26", "EUR")

        async def show(drafts):
            chat: list[FakeMessage] = []
            batch_id = await handlers.photos.add(USER, handlers.PhotoBatch(drafts))
            message = FakeMessage(chat, 0, {}, ui.photo_summary(drafts))
            message.reply_markup = ui.photo_confirm_keyboard(batch_id, drafts)
            return message, chat

        # Read in soles; corrected to dollars for the whole photo.
        message, chat = await show(screenshot("PEN"))
        assert "−S/12.00" in message.text
        await press(message, "💱 Currency")
        await press(message, "US$ USD")
        assert "−US$12.00" in message.text and "−US$8.50" in message.text and "S/" not in message.text
        await press(message, "✅ Yes")
        await press(chat[0], "Groceries")
        assert "−US$12.00" in chat[0].text and "✅ Saved" in chat[0].text

        # The second screenshot, left in soles: the shared row is noticed anyway; the other one is new.
        message, chat = await show(screenshot("PEN"))
        await press(message, "✅ Yes")
        await press(chat[0], "⭐ Groceries")  # my history suggests it now
        assert "already logged, in another currency" in chat[0].text and "−US$12.00" in chat[0].text
        await press(chat[1], "Groceries")
        assert "✅ Saved" in chat[1].text and len(syncs) == 2

        # Another day or another payment method is another payment.
        async with factory() as s:
            ids = {m.name: m.id for m in await repository.payment_methods(s, USER)}
            for date, method, found in (
                (day, "BCP Credit", True),
                (day + dt.timedelta(days=1), "BCP Credit", False),
                (day, "N26", False),
            ):
                dup = await repository.find_duplicate(s, USER, date, Decimal("-12.00"), "EUR", ids[method])
                assert (dup is not None) == found

    run(scenario)


def test_sheet_rows():
    async def scenario(factory):
        async with factory() as s, s.begin():
            await repository.ensure_user(s, USER)
            visa = await repository.get_or_create_payment_method(s, USER, "BCP Credit", "USD")
            visa.statement_day = 10
            cat = await repository.get_or_create_category(s, USER, "Subscription")
            await s.flush()
            methods = {m.name: m for m in await repository.payment_methods(s, USER)}
            for day, desc in ((5, "Netflix"), (20, "Spotify")):
                draft = Draft(desc, Decimal("9.99"), "USD", dt.date(2026, 8, day), payment_method="BCP Credit")
                s.add_all(_to_transactions(draft, USER, cat.id, methods))
        async with factory() as s:
            await repository.set_sheet(s, USER, "abc")
            await s.commit()
        async with factory() as s:
            return await repository.sheet_rows(s, USER), await repository.get_sheet(s, USER)

    rows, sheet_id = run(scenario)
    assert sheet_id == "abc"
    # From the newest to the oldest; the card's cycle as in Notion.
    assert [(r[0], r[1], r[6]) for r in rows] == [
        ("Spotify", -9.99, "Aug–Sep 2026"),
        ("Netflix", -9.99, "Jul–Aug 2026"),
    ]


def test_pending_store_survives_restart(monkeypatch):
    """Drafts live in Postgres: another PendingStore object (= the server restarted) sees them."""
    from sqlalchemy import text, update

    from finora.bot import pending
    from finora.db.models import PendingItem

    async def scenario(factory):
        monkeypatch.setattr(pending, "_session", lambda: factory())
        draft = Draft("Lidl", Decimal("14.60"), "EUR", dt.date(2026, 12, 20), payment_method="N26")
        pid = await pending.PendingStore("draft").add(USER, draft)

        after_restart = pending.PendingStore("draft")
        item = await after_restart.get(pid, USER)
        assert item.value == draft and item.user_id == USER
        assert await after_restart.get(pid, 999) is None  # nobody touches other people's drafts
        assert await pending.PendingStore("photo").get(pid, USER) is None  # nor with the wrong kind

        item.value.payment_method = "BCP"  # a change in a handler only counts if it is saved
        await after_restart.save(pid, item.value)
        assert (await after_restart.get(pid, USER)).value.payment_method == "BCP"

        async with factory() as s, s.begin():  # someone changes the data without knowing the key
            await s.execute(update(PendingItem).values(data=PendingItem.data.op("||")(b"x")))
        assert await after_restart.get(pid, USER) is None

        old = await after_restart.add(USER, draft)
        async with factory() as s, s.begin():  # 25 h ago
            await s.execute(
                update(PendingItem).where(PendingItem.id == old).values(created_at=text("now() - interval '25 hours'"))
            )
        assert await after_restart.get(old, USER) is None  # expired
        await after_restart.add(USER, draft)  # each add cleans up the old ones
        async with factory() as s:
            assert await s.get(PendingItem, old) is None

        await after_restart.pop(pid)
        assert await after_restart.get(pid, USER) is None

    run(scenario)


def test_webhook_end_to_end(monkeypatch):
    """Production: the server registers its URL in Telegram; a message comes in through POST /telegram and
    the card goes out; the tap saves it and syncs the Sheet; a repeated one is ignored; no secret, 401."""
    import asyncio
    import datetime as _dt

    from aiogram.client.session.base import BaseSession
    from aiogram.methods import SendMessage, SetWebhook
    from aiogram.types import Message
    from aiohttp.test_utils import TestClient, TestServer

    from finora.bot import app, handlers, pending
    from finora.config import Settings

    sent: list = []

    class FakeTelegram(BaseSession):
        """Answers like the Telegram API, without a network: keeps whatever the bot asks for."""

        async def make_request(self, bot, method, timeout=None):
            sent.append(method)
            if isinstance(method, SendMessage):
                data = {
                    "message_id": len(sent),
                    "date": 0,
                    "chat": {"id": USER, "type": "private"},
                    "text": method.text,
                }
                return Message.model_validate(data, context={"bot": bot})
            return True

        async def stream_content(self, *args, **kwargs):
            yield b""

        async def close(self):
            pass

    async def until(condition):
        """The bot answers Telegram right away and handles the message in the background: wait for it."""
        async with asyncio.timeout(10):
            while not condition():
                await asyncio.sleep(0.01)

    synced: list[int] = []

    async def fake_sync(user_id, *args, **kwargs):
        synced.append(user_id)
        return 1

    settings = Settings(
        telegram_bot_token="123:abc",
        allowed_user_ids=str(USER),
        render_external_url="https://finora.example",
        _env_file=None,
    )
    monkeypatch.setattr(handlers, "allowed", lambda uid: True)
    monkeypatch.setattr(handlers.sheets_sync, "sync_user", fake_sync)
    monkeypatch.setattr(handlers.sheets_sync, "DELAY_SECONDS", 0)

    def update(update_id: int, **body) -> dict:
        return {"update_id": update_id, **body}

    user = {"id": USER, "is_bot": False, "first_name": "Demo"}
    chat = {"id": USER, "type": "private"}
    text_msg = update(1, message={"message_id": 10, "date": 0, "chat": chat, "from": user, "text": "lidl 14.60"})
    headers = {"X-Telegram-Bot-Api-Secret-Token": app.webhook_secret(settings)}

    async def scenario(factory):
        for module, name in ((handlers, "session"), (pending, "_session"), (app, "_session")):
            monkeypatch.setattr(module, name, lambda: factory())
        bot = app.make_bot(settings)
        bot.session = FakeTelegram()
        web_app = app.make_web_app(bot, app.make_dispatcher(webhook=True), settings)
        async with TestClient(TestServer(web_app)) as client:
            hook = next(m for m in sent if isinstance(m, SetWebhook))  # it registered itself on start
            assert hook.url == "https://finora.example/telegram" and hook.secret_token == app.webhook_secret(settings)
            assert (await client.get("/health")).status == 200
            assert (await client.post(app.WEBHOOK_PATH, json=text_msg)).status == 401  # without the secret

            assert (await client.post(app.WEBHOOK_PATH, json=text_msg, headers=headers)).status == 200
            await until(lambda: isinstance(sent[-1], SendMessage))
            card = sent[-1]
            assert "Lidl" in card.text and "Category?" in card.text
            button = card.reply_markup.inline_keyboard[0][0].callback_data
            assert button.startswith("c|")

            calls = len(sent)
            assert (await client.post(app.WEBHOOK_PATH, json=text_msg, headers=headers)).status == 200
            await asyncio.sleep(0.3)
            assert len(sent) == calls  # the same update_id again: ignored

            tap = update(
                2,
                callback_query={
                    "id": "q1",
                    "from": user,
                    "chat_instance": "1",
                    "data": button,
                    "message": {"message_id": 11, "date": 1766500000, "chat": chat, "text": card.text},
                },
            )
            assert (await client.post(app.WEBHOOK_PATH, json=tap, headers=headers)).status == 200
            # It edited the card and synced the Sheet (in no fixed order: the Sheet runs in another task).
            await until(lambda: any("✅ Saved" in (getattr(m, "text", None) or "") for m in sent[calls:]))
            await until(lambda: synced == [USER])

        async with factory() as s:
            saved = await s.scalar(select(Transaction).where(Transaction.user_id == USER))
        assert saved.description == "Lidl" and saved.amount == Decimal("-14.60") and saved.date <= _dt.date.today()

    run(scenario)
