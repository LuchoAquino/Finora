# Finora

[![CI](https://github.com/LuchoAquino/finora/actions/workflows/ci.yml/badge.svg)](https://github.com/LuchoAquino/finora/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-17-4169E1?logo=postgresql&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-2496ED?logo=docker&logoColor=white)
![Telegram](https://img.shields.io/badge/Telegram_Bot-26A5E4?logo=telegram&logoColor=white)
![Google Sheets](https://img.shields.io/badge/Google_Sheets-34A853?logo=googlesheets&logoColor=white)
![Render](https://img.shields.io/badge/Render-000000?logo=render&logoColor=white)

A Telegram bot that tracks personal finances. Send it an expense as **text, a voice note, a photo of a receipt or a bank statement PDF**. It extracts the transactions, asks you to confirm the category and any possible duplicate, and saves them to Postgres and a Google Sheet.

<!-- DEMO: edit this file on github.com and drag the .mp4 here; GitHub turns it into a player. -->

| You send | How it is read |
|---|---|
| ✍️ `lidl 14.60 n26` | Rules, no AI, in English or Spanish. Complex messages go to a language model |
| 🎙 A voice note | Whisper, then the same path as text |
| 📷 A receipt or a banking app screenshot | A vision model transcribes it; code decides the total, currency and payment method |
| 📄 A bank statement (BCP account or credit card, N26, BNP Paribas, Revolut) | One parser per format, no AI. Checks that balances add up and compares it with what you already logged |

## How it works

```mermaid
flowchart LR
    U([You]) <--> T[Telegram]
    T -- webhook --> B[Bot in Docker<br/>on Render]
    B <-- when rules are not enough --> AI[Groq, with Gemini<br/>as fallback]
    B <--> DB[(Postgres<br/>on Neon)]
    B -- rewrites the view --> S[Google Sheets]
    G[git push] --> CI[GitHub Actions<br/>lint, tests, image] -- if green --> B
```

- **AI only where it is needed.** Simple messages and bank PDFs are read with plain code: free, fast and predictable.
- **The user decides.** The bot suggests a category and flags duplicates, but never merges or deletes on its own.
- **It survives restarts.** Drafts live in Postgres, and messages that Telegram sends twice are handled once.
- **Private by design.** Photos, audio and PDFs are never stored, only their hash. The webhook rejects any call without its secret.
- **Runs for free.** Replacing a heavy AI library with a small client cut memory from 475 MB to 232 MB, so it fits a 512 MB server.

## Run it locally

You need Docker, [uv](https://docs.astral.sh/uv/) and a bot token from [@BotFather](https://t.me/BotFather).

```bash
cp .env.example .env   # fill in your keys
make install
make up                # Postgres in Docker
make migrate           # create the tables
make bot               # start the bot
make test
```

`make help` lists every command.

## Docs

[Plan and decisions](docs/plan.md) · [Build log, phase by phase](docs/log/) · [Deployment guide](docs/deployment.md)
