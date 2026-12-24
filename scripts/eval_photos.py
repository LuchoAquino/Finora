"""Evalúa la lectura de fotos contra muestras anotadas a mano.

    make eval-photos                                     # todas las de data/private/samples/expected.json
    uv run python scripts/eval_photos.py cuenta-clasica  # solo algunas

Cada foto se reduce como la manda Telegram (≤1280 px) y pasa por llm.extract_image, igual que
en el bot, con mis medios de pago y tarjetas reales de la base de datos. Por cada movimiento
esperado se compara fecha, monto (con signo), moneda y medio de pago.

Gasta ~1 petición de visión por foto (de 100 al día) y respeta el límite por minuto de Groq,
así que tarda ~30 s por foto.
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
FIELDS = ("fecha", "monto", "moneda", "medio")


def telegram_like(path: Path, max_side: int = 1280) -> bytes:
    """Reduce la foto como Telegram (lado mayor ≤1280 px, a mitades) y la recomprime en JPEG."""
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
        # El 5.º campo (la categoría que sugiere el modelo) solo se muestra: la categoría siempre la elijo yo.
        got = [(d.date.isoformat(), d.signed_amount, d.currency, d.payment_method, d.category_guess) for d in drafts]
        print(f"\n{name}  ({len(got)} leídos / {len(rows)} esperados, {time.time() - start:.0f} s)")
        pool = list(got)
        for date, amount, currency, method in rows:
            want = (date, Decimal(amount), currency, method)
            # Empareja con el leído más parecido (mismo monto primero), para no penalizar el orden.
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
            detail = f"   ⭐ {best[4]}" if all(ok) else f"   ← leí {best}"
            print(f"  {mark} {date} {amount:>8} {currency} {method}{detail}")
        extra += len(pool)
        for g in pool:
            print(f"  ⚠️ sobra: {g}")

    print(f"\n{total} movimientos esperados · {extra} inventados de más")
    for field in FIELDS:
        print(f"  {field:<7} {hits[field]}/{total}  ({hits[field] / total:.0%})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--user", type=int, help="id de Telegram (por defecto, el único de ALLOWED_USER_IDS)")
    parser.add_argument("only", nargs="*", help="solo las muestras cuyo nombre contenga esto (p. ej. cuenta-clasica)")
    args = parser.parse_args()
    user = args.user or next(iter(get_settings().allowed_ids))
    asyncio.run(main(user, args.only))
