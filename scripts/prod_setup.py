"""Prepara producción, una sola vez: `make prod-setup`.

1. Pide la URL de Neon (no se ve al pegarla) y crea `secrets/prod.env`: las variables que después
   se pegan en Render. git ignora `secrets/`, y ningún valor se muestra en pantalla.
2. Crea las tablas en Neon.
3. Copia mis datos del Postgres local a Neon.

Se puede repetir: si `secrets/prod.env` ya está completo, lo usa; si Neon ya tiene usuarios, no copia nada.
"""

import base64
import os
import re
import subprocess
import sys
from getpass import getpass
from pathlib import Path

import psycopg
from dotenv import dotenv_values
from psycopg import sql

from finora.config import Settings

LOCAL_ENV, PROD_ENV = Path(".env"), Path("secrets/prod.env")
SERVICE_ACCOUNT = Path("secrets/google-service-account.json")
REQUIRED = ["TELEGRAM_BOT_TOKEN", "ALLOWED_USER_IDS", "GROQ_API_KEY", "GEMINI_API_KEY"]

# En orden: primero las tablas que otras referencian. `pending` y `processed_updates` no se copian:
# son tablas de trabajo del bot.
TABLES = ["users", "payment_methods", "categories", "transactions"]
WITH_SEQUENCE = {"payment_methods", "categories"}  # su id es un número que da la base
CHECK = """
    SELECT coalesce(m.name, '(sin medio)'), t.currency, count(*), sum(t.amount)
    FROM transactions t LEFT JOIN payment_methods m ON m.id = t.payment_method_id
    GROUP BY 1, 2
"""


def neon_url(pasted: str) -> str:
    """Saca la URL de lo que se copie en Neon: sola, dentro de `psql '…'` o como `DATABASE_URL=…`."""
    found = re.search(r"postgres(?:ql)?://[^\s'\"]+", pasted)
    if not found or ".neon.tech" not in found[0]:
        raise SystemExit("Eso no parece una URL de Neon (postgresql://…neon.tech/…)")
    if "*" in found[0]:
        raise SystemExit("La contraseña está tapada con ****: en Neon, toca 'Show password' o el botón de copiar")
    # La del pooler es la misma con "-pooler" en el servidor; las migraciones necesitan la directa.
    return found[0].replace("-pooler.", ".", 1)


def write_prod_env() -> None:
    current = dotenv_values(LOCAL_ENV)
    if missing := [k for k in REQUIRED if not current.get(k)]:
        raise SystemExit(f"Faltan en {LOCAL_ENV}: {', '.join(missing)}")
    if not SERVICE_ACCOUNT.exists():
        raise SystemExit(f"Falta {SERVICE_ACCOUNT} (la cuenta de servicio de Google Sheets)")
    url = neon_url(getpass("Pega la URL de Neon y pulsa Enter (no se ve al pegar): "))
    values = {
        "DATABASE_URL": url,
        **{k: current[k] for k in REQUIRED},
        "OWN_NAMES": current.get("OWN_NAMES") or "",
        # En base64 es una sola línea sin comillas ni saltos: se pega en Render sin que nada se rompa.
        "GOOGLE_SERVICE_ACCOUNT_BASE64": base64.b64encode(SERVICE_ACCOUNT.read_bytes()).decode(),
    }
    PROD_ENV.touch(mode=0o600)
    PROD_ENV.chmod(0o600)  # solo yo puedo leerlo
    with PROD_ENV.open("w") as f:
        f.writelines(f"{k}={v}\n" for k, v in values.items() if v)
    print(f"✅ {PROD_ENV} creado")


def query(text: str, table: str, columns: list[str] | None = None) -> sql.Composed:
    """Arma una consulta con los nombres de tabla y columnas entre comillas."""
    names = sql.SQL(", ").join(map(sql.Identifier, columns or []))
    return sql.SQL(text).format(table=sql.Identifier(table), columns=names)


def copy_all(source: psycopg.Connection, target: psycopg.Connection) -> bool:
    """Copia todo en UNA transacción: si algo falla o las sumas no coinciden, Neon queda como estaba."""
    if target.execute("SELECT count(*) FROM users").fetchone()[0]:
        return False
    for table in TABLES:
        columns = [d.name for d in source.execute(query("SELECT * FROM {table} LIMIT 0", table)).description]
        out = query("COPY {table} ({columns}) TO STDOUT", table, columns)
        into = query("COPY {table} ({columns}) FROM STDIN", table, columns)
        with source.cursor() as read, target.cursor() as write, read.copy(out) as rows, write.copy(into) as sink:
            for chunk in rows:
                sink.write(chunk)
        if table in WITH_SEQUENCE:
            # El próximo id tiene que seguir después de los copiados; si no, chocaría con uno existente.
            sequence = target.execute("SELECT pg_get_serial_sequence(%s, 'id')", [table]).fetchone()[0]
            target.execute(query("SELECT setval(%s, coalesce((SELECT max(id) FROM {table}), 1))", table), [sequence])
        here, there = (c.execute(query("SELECT count(*) FROM {table}", table)).fetchone()[0] for c in (source, target))
        if here != there:
            raise SystemExit(f"{table}: {here} filas aquí y {there} en Neon. No guardé nada.")
        print(f"  {table}: {here} filas")
    # Se ordenan aquí y no en SQL: cada base ordena el texto a su manera y las listas saldrían distintas.
    if sorted(source.execute(CHECK).fetchall()) != sorted(target.execute(CHECK).fetchall()):
        raise SystemExit("Las sumas por medio de pago y moneda no coinciden. No guardé nada.")
    return True


def main() -> None:
    if os.environ.get("DATABASE_URL"):
        raise SystemExit("Tienes DATABASE_URL exportada en la terminal y le ganaría a los archivos: unset DATABASE_URL")
    if not PROD_ENV.exists() or not PROD_ENV.read_text().strip():
        write_prod_env()
    elif missing := [k for k in ["DATABASE_URL", *REQUIRED] if not dotenv_values(PROD_ENV).get(k)]:
        raise SystemExit(f"A {PROD_ENV} le falta {', '.join(missing)}. Bórralo y repite: lo creo yo completo.")
    else:
        print(f"{PROD_ENV} ya está completo: lo uso tal cual")

    print("▶ Tablas en Neon")
    env = {**os.environ, "FINORA_ENV_FILE": str(PROD_ENV)}
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], env=env, check=True)

    print("▶ Copiando mis datos")
    local, prod = (Settings(_env_file=p).psycopg_url for p in (LOCAL_ENV, PROD_ENV))
    if local == prod:
        raise SystemExit("El origen y el destino son la misma base")
    with psycopg.connect(local) as source, psycopg.connect(prod) as target:
        source.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")  # una foto fija del local
        copied = copy_all(source, target)
    if copied:
        print("✅ Copiado: mismas filas y mismas sumas por medio de pago y moneda.")
    else:
        print("Neon ya tenía datos: no copié nada.")
    print(f"Ahora pega el contenido de {PROD_ENV} en Render (docs/despliegue.md).")


if __name__ == "__main__":
    main()
