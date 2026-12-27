"""Sets up production, just once: `make prod-setup`.

1. Asks for the Neon URL (hidden while pasting) and creates `secrets/prod.env`: the variables that are
   then pasted into Render. git ignores `secrets/`, and no value is shown on screen.
2. Creates the tables in Neon.
3. Copies my data from the local Postgres to Neon.

It can be repeated: if `secrets/prod.env` is complete, it is used; if Neon already has users, nothing is copied.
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

# In order: first the tables that others reference. `pending` and `processed_updates` are not copied:
# they are working tables of the bot.
TABLES = ["users", "payment_methods", "categories", "transactions"]
WITH_SEQUENCE = {"payment_methods", "categories"}  # their id is a number given by the database
CHECK = """
    SELECT coalesce(m.name, '(no method)'), t.currency, count(*), sum(t.amount)
    FROM transactions t LEFT JOIN payment_methods m ON m.id = t.payment_method_id
    GROUP BY 1, 2
"""


def neon_url(pasted: str) -> str:
    """Finds the URL in whatever is copied from Neon: alone, inside `psql '…'` or as `DATABASE_URL=…`."""
    found = re.search(r"postgres(?:ql)?://[^\s'\"]+", pasted)
    if not found or ".neon.tech" not in found[0]:
        raise SystemExit("That doesn't look like a Neon URL (postgresql://…neon.tech/…)")
    if "*" in found[0]:
        raise SystemExit("The password is hidden with ****: in Neon, use 'Show password' or the copy button")
    # The pooler URL is the same one with "-pooler" in the host; migrations need the direct one.
    return found[0].replace("-pooler.", ".", 1)


def write_prod_env() -> None:
    current = dotenv_values(LOCAL_ENV)
    if missing := [k for k in REQUIRED if not current.get(k)]:
        raise SystemExit(f"Missing in {LOCAL_ENV}: {', '.join(missing)}")
    if not SERVICE_ACCOUNT.exists():
        raise SystemExit(f"{SERVICE_ACCOUNT} is missing (the Google Sheets service account)")
    url = neon_url(getpass("Paste the Neon URL and press Enter (it stays hidden): "))
    values = {
        "DATABASE_URL": url,
        **{k: current[k] for k in REQUIRED},
        "OWN_NAMES": current.get("OWN_NAMES") or "",
        # In base64 it is a single line without quotes or breaks: it can be pasted into Render safely.
        "GOOGLE_SERVICE_ACCOUNT_BASE64": base64.b64encode(SERVICE_ACCOUNT.read_bytes()).decode(),
    }
    PROD_ENV.touch(mode=0o600)
    PROD_ENV.chmod(0o600)  # only I can read it
    with PROD_ENV.open("w") as f:
        f.writelines(f"{k}={v}\n" for k, v in values.items() if v)
    print(f"✅ {PROD_ENV} created")


def query(text: str, table: str, columns: list[str] | None = None) -> sql.Composed:
    """Builds a query with the table and column names quoted."""
    names = sql.SQL(", ").join(map(sql.Identifier, columns or []))
    return sql.SQL(text).format(table=sql.Identifier(table), columns=names)


def copy_all(source: psycopg.Connection, target: psycopg.Connection) -> bool:
    """Copies everything in ONE transaction: if something fails or the sums differ, Neon stays as it was."""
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
            # The next id has to follow the copied ones; otherwise it would clash with an existing one.
            sequence = target.execute("SELECT pg_get_serial_sequence(%s, 'id')", [table]).fetchone()[0]
            target.execute(query("SELECT setval(%s, coalesce((SELECT max(id) FROM {table}), 1))", table), [sequence])
        here, there = (c.execute(query("SELECT count(*) FROM {table}", table)).fetchone()[0] for c in (source, target))
        if here != there:
            raise SystemExit(f"{table}: {here} rows here and {there} in Neon. I saved nothing.")
        print(f"  {table}: {here} rows")
    # Sorted here and not in SQL: each database sorts text its own way and the lists would differ.
    if sorted(source.execute(CHECK).fetchall()) != sorted(target.execute(CHECK).fetchall()):
        raise SystemExit("The sums per payment method and currency don't match. I saved nothing.")
    return True


def main() -> None:
    if os.environ.get("DATABASE_URL"):
        raise SystemExit("DATABASE_URL is exported in this terminal and would override the files: unset DATABASE_URL")
    if not PROD_ENV.exists() or not PROD_ENV.read_text().strip():
        write_prod_env()
    elif missing := [k for k in ["DATABASE_URL", *REQUIRED] if not dotenv_values(PROD_ENV).get(k)]:
        raise SystemExit(f"{PROD_ENV} is missing {', '.join(missing)}. Delete it and repeat: I'll create it in full.")
    else:
        print(f"{PROD_ENV} is already complete: using it as is")

    print("▶ Tables in Neon")
    env = {**os.environ, "FINORA_ENV_FILE": str(PROD_ENV)}
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], env=env, check=True)

    print("▶ Copying my data")
    local, prod = (Settings(_env_file=p).psycopg_url for p in (LOCAL_ENV, PROD_ENV))
    if local == prod:
        raise SystemExit("The source and the target are the same database")
    with psycopg.connect(local) as source, psycopg.connect(prod) as target:
        source.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")  # a fixed snapshot of the local one
        copied = copy_all(source, target)
    if copied:
        print("✅ Copied: same rows and same sums per payment method and currency.")
    else:
        print("Neon already had data: I copied nothing.")
    print(f"Now paste the contents of {PROD_ENV} into Render (docs/deployment.md).")


if __name__ == "__main__":
    main()
