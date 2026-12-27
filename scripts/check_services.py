"""Checks that every external service responds with the settings in `.env`.

Usage: `make check`. Each check is independent: if a key is missing it is marked as "not configured"
and the next one runs. It never prints secrets.

What each check answers:
- Postgres:  can I connect? which version is it?
- Telegram:  is the token valid? what is the bot called?
- Groq:      which audio (Whisper) and vision models are there? how many requests per day does the
             free plan allow? (read from the headers of a minimal request)
- Gemini:    does the key work? (it is the fallback if Groq's quota runs out)
- Sheets:    can the service account write to the test Sheet? does GOOGLEFINANCE give the PEN→EUR
             and USD→EUR rates? (used for the totals in EUR)
"""

import json
import sys
import time
from collections.abc import Callable

import httpx

from finora.config import Settings, get_settings

OK, FAIL, SKIP = "✅", "❌", "⏭️ "
TIMEOUT = httpx.Timeout(20.0)


class Skip(Exception):
    """Missing configuration: not an error, it just can't be checked yet."""


def check_postgres(s: Settings) -> str:
    import psycopg

    with psycopg.connect(s.psycopg_url, connect_timeout=5) as conn:
        version = conn.execute("SHOW server_version").fetchone()[0]
    host = s.database_url.split("@")[-1].split("/")[0]  # without user or password
    return f"Postgres {version} at {host}"


def check_telegram(s: Settings) -> str:
    if not s.telegram_bot_token:
        raise Skip("TELEGRAM_BOT_TOKEN is missing")
    token = s.telegram_bot_token.get_secret_value()
    r = httpx.get(f"https://api.telegram.org/bot{token}/getMe", timeout=TIMEOUT)
    r.raise_for_status()
    bot = r.json()["result"]
    return f"bot @{bot['username']} ({bot['first_name']})"


def check_groq(s: Settings) -> str:
    if not s.groq_api_key:
        raise Skip("GROQ_API_KEY is missing")
    headers = {"Authorization": f"Bearer {s.groq_api_key.get_secret_value()}"}
    base = "https://api.groq.com/openai/v1"

    models = httpx.get(f"{base}/models", headers=headers, timeout=TIMEOUT)
    models.raise_for_status()
    data = [m for m in models.json()["data"] if m.get("active", True)]
    # Each model declares what it accepts (`input_modalities`): that tells which one takes audio or images.
    audio = sorted(m["id"] for m in data if "audio" in m.get("input_modalities", []))
    vision = sorted(m["id"] for m in data if "image" in m.get("input_modalities", []))

    def limits(model: str) -> str:
        """A minimal request (1 token) to read the plan's real limits from the headers."""
        r = httpx.post(
            f"{base}/chat/completions",
            headers=headers,
            json={"model": model, "messages": [{"role": "user", "content": "ok"}], "max_tokens": 1},
            timeout=TIMEOUT,
        )
        if r.status_code != 200:
            return f"{model}: HTTP {r.status_code}"
        rpd = r.headers.get("x-ratelimit-limit-requests", "?")
        tpm = r.headers.get("x-ratelimit-limit-tokens", "?")
        return f"{model}: {rpd} requests/day, {tpm} tokens/min"

    # The models Finora uses: a text one with structured output and the vision one.
    text_model = "openai/gpt-oss-20b" if any(m["id"] == "openai/gpt-oss-20b" for m in data) else None
    probes = [limits(m) for m in (text_model, *vision[:1]) if m]
    return (
        f"{len(data)} models\n"
        f"     audio:  {', '.join(audio) or 'none'}\n"
        f"     vision: {', '.join(vision) or 'none'}\n" + "".join(f"     limits {p}\n" for p in probes).rstrip()
    )


def check_gemini(s: Settings) -> str:
    if not s.gemini_api_key:
        raise Skip("GEMINI_API_KEY is missing")
    r = httpx.get(
        "https://generativelanguage.googleapis.com/v1beta/models",
        headers={"x-goog-api-key": s.gemini_api_key.get_secret_value()},  # in a header, not in the URL
        timeout=TIMEOUT,
    )
    r.raise_for_status()
    names = [m["name"].removeprefix("models/") for m in r.json().get("models", [])]
    flash = [n for n in names if "flash" in n][:4]
    return f"{len(names)} models (e.g. {', '.join(flash)})"


def check_sheets(s: Settings) -> str:
    import gspread

    path = s.google_service_account_file
    if not path.exists():
        raise Skip(f"the service account JSON is missing at {path}")
    email = json.loads(path.read_text())["client_email"]
    if not s.google_test_sheet_url:
        raise Skip(f"GOOGLE_TEST_SHEET_URL is missing (share it as Editor with {email})")

    sheet = gspread.service_account(filename=path).open_by_url(s.google_test_sheet_url)
    try:
        ws = sheet.worksheet("finora_check")
    except gspread.WorksheetNotFound:
        ws = sheet.add_worksheet("finora_check", rows=5, cols=3)
    ws.update(
        [
            ["PEN→EUR", '=GOOGLEFINANCE("CURRENCY:PENEUR")'],
            ["USD→EUR", '=GOOGLEFINANCE("CURRENCY:USDEUR")'],
        ],
        "A1:B2",
        value_input_option="USER_ENTERED",  # so that it is evaluated as a formula
    )
    time.sleep(3)  # GOOGLEFINANCE takes a moment to calculate
    rates = ws.get("A1:B2")
    shown = ", ".join(f"{k} = {v}" for k, v in rates)
    return f"'{sheet.title}' accessible as {email}\n     GOOGLEFINANCE: {shown}"


CHECKS: list[tuple[str, Callable[[Settings], str]]] = [
    ("Postgres", check_postgres),
    ("Telegram", check_telegram),
    ("Groq", check_groq),
    ("Gemini", check_gemini),
    ("Sheets", check_sheets),
]


def main() -> int:
    settings = get_settings()
    failures = 0
    for name, check in CHECKS:
        try:
            print(f"{OK} {name:<9}{check(settings)}")
        except Skip as e:
            print(f"{SKIP} {name:<9}not configured: {e}")
        except httpx.HTTPStatusError as e:
            failures += 1
            print(f"{FAIL} {name:<9}HTTP {e.response.status_code}: {e.response.text[:200]}")
        except Exception as e:  # noqa: BLE001 — the other checks should still run
            failures += 1
            print(f"{FAIL} {name:<9}{type(e).__name__}: {e}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
