"""Fase 0: comprueba que cada servicio externo responde con la configuración de `.env`.

Uso: `make check`. Cada comprobación es independiente: si falta una clave se marca
como "sin configurar" y se sigue con la siguiente. Nunca imprime secretos.

Qué responde cada comprobación:
- Postgres:  ¿me puedo conectar? ¿qué versión es?
- Telegram:  ¿el token es válido? ¿cómo se llama el bot?
- Groq:      ¿qué modelos de audio (Whisper) y de visión hay? ¿cuántas peticiones por día
             permite el plan gratis? (lo leemos de las cabeceras de una petición mínima)
- Gemini:    ¿la clave funciona? (es el respaldo si Groq se queda sin cuota)
- Sheets:    ¿la cuenta de servicio puede escribir en el Sheet de prueba? ¿GOOGLEFINANCE
             da el tipo de cambio PEN→EUR y USD→EUR? (lo usaremos para los totales en EUR)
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
    """Falta configuración: no es un error, solo no se puede comprobar todavía."""


def check_postgres(s: Settings) -> str:
    import psycopg

    with psycopg.connect(s.psycopg_url, connect_timeout=5) as conn:
        version = conn.execute("SHOW server_version").fetchone()[0]
    host = s.database_url.split("@")[-1].split("/")[0]  # sin usuario ni contraseña
    return f"Postgres {version} en {host}"


def check_telegram(s: Settings) -> str:
    if not s.telegram_bot_token:
        raise Skip("falta TELEGRAM_BOT_TOKEN")
    token = s.telegram_bot_token.get_secret_value()
    r = httpx.get(f"https://api.telegram.org/bot{token}/getMe", timeout=TIMEOUT)
    r.raise_for_status()
    bot = r.json()["result"]
    return f"bot @{bot['username']} ({bot['first_name']})"


def check_groq(s: Settings) -> str:
    if not s.groq_api_key:
        raise Skip("falta GROQ_API_KEY")
    headers = {"Authorization": f"Bearer {s.groq_api_key.get_secret_value()}"}
    base = "https://api.groq.com/openai/v1"

    models = httpx.get(f"{base}/models", headers=headers, timeout=TIMEOUT)
    models.raise_for_status()
    data = [m for m in models.json()["data"] if m.get("active", True)]
    # Cada modelo declara qué acepta (`input_modalities`): así sabemos cuál lee audio o imágenes.
    audio = sorted(m["id"] for m in data if "audio" in m.get("input_modalities", []))
    vision = sorted(m["id"] for m in data if "image" in m.get("input_modalities", []))

    def limits(model: str) -> str:
        """Petición mínima (1 token) para leer los límites reales del plan en las cabeceras."""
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
        return f"{model}: {rpd} peticiones/día, {tpm} tokens/min"

    # Los modelos que usará Finora: uno de texto con salida estructurada y el de visión.
    text_model = "openai/gpt-oss-20b" if any(m["id"] == "openai/gpt-oss-20b" for m in data) else None
    probes = [limits(m) for m in (text_model, *vision[:1]) if m]
    return (
        f"{len(data)} modelos\n"
        f"     audio:  {', '.join(audio) or 'ninguno'}\n"
        f"     visión: {', '.join(vision) or 'ninguno'}\n" + "".join(f"     límites {p}\n" for p in probes).rstrip()
    )


def check_gemini(s: Settings) -> str:
    if not s.gemini_api_key:
        raise Skip("falta GEMINI_API_KEY")
    r = httpx.get(
        "https://generativelanguage.googleapis.com/v1beta/models",
        headers={"x-goog-api-key": s.gemini_api_key.get_secret_value()},  # en cabecera, no en la URL
        timeout=TIMEOUT,
    )
    r.raise_for_status()
    names = [m["name"].removeprefix("models/") for m in r.json().get("models", [])]
    flash = [n for n in names if "flash" in n][:4]
    return f"{len(names)} modelos (p. ej. {', '.join(flash)})"


def check_sheets(s: Settings) -> str:
    import gspread

    path = s.google_service_account_file
    if not path.exists():
        raise Skip(f"falta el JSON de la cuenta de servicio en {path}")
    email = json.loads(path.read_text())["client_email"]
    if not s.google_test_sheet_url:
        raise Skip(f"falta GOOGLE_TEST_SHEET_URL (compártelo como Editor con {email})")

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
        value_input_option="USER_ENTERED",  # para que se evalúe como fórmula
    )
    time.sleep(3)  # GOOGLEFINANCE tarda un momento en calcular
    rates = ws.get("A1:B2")
    shown = ", ".join(f"{k} = {v}" for k, v in rates)
    return f"'{sheet.title}' accesible como {email}\n     GOOGLEFINANCE: {shown}"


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
            print(f"{SKIP} {name:<9}sin configurar: {e}")
        except httpx.HTTPStatusError as e:
            failures += 1
            print(f"{FAIL} {name:<9}HTTP {e.response.status_code}: {e.response.text[:200]}")
        except Exception as e:  # noqa: BLE001 — queremos seguir con las demás comprobaciones
            failures += 1
            print(f"{FAIL} {name:<9}{type(e).__name__}: {e}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
