# Build log · Phase 6: production

> The bot lives on Render and the data on Neon, without my PC and without paying anything. Deployed in December 2026 ([guide](../deployment.md)).

## 1. Where it lives

I started with Google Cloud Run and dropped it while setting it up: although the usage fit the free tier, it asked for a **€30 prepayment**. **Render** gives a 512 MB server for free and deploys from GitHub, so all the deployment scripts became unnecessary too.

| Piece | Service | Why |
|---|---|---|
| Bot | **Render** Free | Reads the repo's `Dockerfile`; deploys only when CI passes |
| Database | **Neon** Free | Real Postgres. Render's free one is deleted after 30 days |
| CI | **GitHub Actions** | Free for public repos |

## 2. From asking to being told

On my PC, the bot asks Telegram in a loop whether there are messages (*polling*). In production it is the other way round: Telegram calls `POST /telegram` (*webhook*). That brings three new problems:

| Problem | Solution |
|---|---|
| Render **stops** the server after 15 min without use and the memory is lost | Drafts live in Postgres (table `pending`, 24 h) |
| While it wakes up, Telegram may **resend** the same message | `processed_updates` remembers the ones already handled |
| Anyone could send fake messages to that URL | Every call must carry a secret; otherwise, **401** |

- **The secret is derived from the bot's token**: one key less to configure.
- **The bot connects itself:** Render tells it its public URL and it registers it in Telegram on start.
- **`make bot` doesn't switch production off:** if the bot is deployed, it refuses and explains what to do.
- **It doesn't start open:** until there are limits per person, it requires `ALLOWED_USER_IDS`.

**Drafts are signed.** They are stored with `pickle`, which can run code when read. That is why they carry an HMAC signature: only what the bot itself wrote is opened.

## 3. A lighter bot

It used **475 MB** on start, almost the whole free server. Half of it was LiteLLM, a library for talking to 100 AI providers, and I use two. Since Groq and Gemini accept the same format, I replaced it with ~110 lines (`llm_client.py`): **232 MB**.

## 4. Docker

- Two stages: one installs, and the final one only holds Python and the dependencies, with an unprivileged user.
- `.dockerignore` is an **allow** list: everything is ignored except the code. With a deny list, a new PDF would slip in by accident.
- Without pymupdf's "AI layout": ~150 MB that Finora doesn't use.

📏 With the same CPU Render gives (0.1), the image takes **~40 s** to be ready and uses ~200 MB. That is why the guide includes an optional ping that keeps it awake.

## 5. CI

On every push to `main` and every PR: style, migrations from scratch, tests against a real Postgres, and that the image starts and rejects calls without the secret. It uses no keys. The tests that read my real PDFs are skipped, because those files aren't in the repo.

## 6. Moving the data

`make prod-setup` creates the tables in Neon and copies my data in **a single transaction**: it compares rows and sums before confirming, and does nothing if there is already data.

🐛 The first real copy failed although the data was the same: I compared the sums in the order each database returned them, and Neon sorts text differently from my Postgres. Now they are sorted in Python before comparing.

Migrations run from my PC (`make prod-migrate`) and not when the server starts: with so little CPU, every start would be slower.

## 7. From Spanish to English

The bot started in Spanish. Moving it to English meant three things beyond the texts:

- **Messages still work in both languages.** "lunch 18 soles cash yesterday" and "almuerzo 18 soles efectivo ayer" give the same transaction, and the old commands (`/resumen`, `/deshacer`…) still answer.
- **Some category and payment method names are part of the logic** ("Own transfer" is excluded from spending), so a reversible migration renames them. Ids and amounts don't change.
- **Google Sheets connected before the change** get their tabs renamed on the next sync, instead of duplicated.
