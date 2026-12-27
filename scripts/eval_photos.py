"""Evaluates photo reading against samples annotated by hand.

    make eval-photos                                     # all of data/private/samples/expected.json
    uv run python scripts/eval_photos.py receipt         # only some of them

Each photo is scaled down as Telegram sends it (≤1280 px) and goes through llm.extract_image, just as
in the bot, with my real payment methods and cards from the database. For each expected transaction it
compares date, amount (signed), currency and payment method.

It uses ~1 vision request per photo (out of 100 a day) and respects Groq's per-minute limit, so it
takes ~30 s per photo.
"""

import argparse
import asyncio
import json
import time
from decimal import Decimal
from pathlib import Path

import pymupdf

from finora import repository
from finora.config import get_settings
from finora.db.session import async_session_factory
from finora.llm import extract_image

SAMPLES = Path("data/private/samples")
FIELDS = ("date", "amount", "currency", "method")


def telegram_like(path: Path, max_side: int = 1280) -> bytes:
    """Scales the photo down like Telegram (longest side ≤1280 px, by halves) and recompresses it as JPEG."""
    pix = pymupdf.Pixmap(str(path))
    n = 0
    while max(pix.width, pix.height) / 2**n > max_side:
        n += 1
    if n:
        pix.shrink(n)
    return pix.tobytes("jpeg", jpg_quality=87)


async def main(user_id: int, only: list[str]) -> None:
    settings = get_settings()
    expected: dict = json.loads((SAMPLES / "expected.json").read_text())
    expected.pop("_doc", None)
    if only:
        expected = {k: v for k, v in expected.items() if any(o in k for o in only)}
    async with async_session_factory()() as s:
        methods = await repository.payment_methods(s, user_id)
        cats = await repository.categories(s, user_id)
    method_currency = {m.name: m.default_currency for m in methods}
    cards = {m.card_last4: m.name for m in methods if m.card_last4}
    today = repository.today(settings.timezone)

    hits = dict.fromkeys(FIELDS, 0)
    total = extra = 0
    for name, rows in expected.items():
        start = time.time()
        drafts = await extract_image(
            telegram_like(SAMPLES / name),
            "image/jpeg",
            "",
            method_currency,
            cards,
            [c.name for c in cats],
            today,
            settings,
        )
        # The 5th field (the category the model suggests) is only shown: I always choose the category.
        got = [(d.date.isoformat(), d.signed_amount, d.currency, d.payment_method, d.category_guess) for d in drafts]
        print(f"\n{name}  ({len(got)} read / {len(rows)} expected, {time.time() - start:.0f} s)")
        pool = list(got)
        for date, amount, currency, method in rows:
            want = (date, Decimal(amount), currency, method)
            # Match with the most similar one read (same amount first), so the order isn't penalized.
            best = max(
                pool,
                key=lambda g: sum(a == b for a, b in zip(g[:4], want, strict=True)) + (g[1] == want[1]),
                default=None,
            )
            if best is not None:
                pool.remove(best)
            ok = [best is not None and best[i] == want[i] for i in range(4)]
            total += 1
            for field, good in zip(FIELDS, ok, strict=True):
                hits[field] += good
            mark = "✅" if all(ok) else "❌"
            detail = f"   ⭐ {best[4]}" if all(ok) else f"   ← read {best}"
            print(f"  {mark} {date} {amount:>8} {currency} {method}{detail}")
        extra += len(pool)
        for g in pool:
            print(f"  ⚠️ extra: {g}")

    print(f"\n{total} expected transactions · {extra} made up")
    for field in FIELDS:
        print(f"  {field:<8} {hits[field]}/{total}  ({hits[field] / total:.0%})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--user", type=int, help="Telegram id (by default, the only one in ALLOWED_USER_IDS)")
    parser.add_argument("only", nargs="*", help="only the samples whose name contains this (e.g. receipt)")
    args = parser.parse_args()
    user = args.user or next(iter(get_settings().allowed_ids))
    asyncio.run(main(user, args.only))
