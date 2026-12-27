# Finora: plan

> Project 1 of my Data/AI portfolio. What was decided, how it is built and what is left. The details of each phase, with the reasons, are in the [build log](log/).

## 1. What it is

A Telegram bot that replaces an expense log kept by hand in Notion. I send it an expense as **text, a voice note, a photo or the bank's PDF**. The bot reads it, **asks me for the category and whether it is a possible duplicate**, and saves it to Postgres and to my Google Sheet, where the statistics are.

**Project rule:** everything free, no card needed.

## 2. Decisions

| Topic | Decision |
|---|---|
| Category | **Always asked.** The bot suggests one (⭐) from my history and I choose with one tap |
| Duplicates | **Always asked.** The bot never merges or deletes on its own |
| Bank PDFs | Mainly there to **check** what I already logged; importing what is missing is optional |
| AI | Only where it is needed: photos, audio and free text. PDFs and simple messages are read with rules |
| Models | **Groq** (text, vision and audio) with **Gemini** as fallback, both free |
| Source of truth | **Postgres**. The Google Sheet is a view that can be rebuilt |
| Production | **Render** (the bot) + **Neon** (the database). Every push deploys itself if CI passes |
| Privacy | Photos, audio and PDFs are not stored: only their SHA-256 fingerprint |
| Language | The bot speaks English and understands messages in English and Spanish |

## 3. Architecture

```
Telegram ──POST /telegram──▶ Render (Docker, 1 server)
                               ├─ read ─────▶ text: rules → AI · audio: Whisper → text
                               │              photo: vision AI · PDF: one parser per bank
                               ├─ suggest ──▶ category ⭐ (history → AI) and payment method
                               ├─ ask ──────▶ buttons: category, method, duplicate?
                               ├──▶ Neon (Postgres): transactions and drafts
                               └──▶ Google Sheets: view and statistics

GitHub ──push to main──▶ Actions (style, tests, image) ──if green──▶ Render deploys
```

## 4. Data

```
users ─┬─< payment_methods
       ├─< categories
       └─< transactions >── payment_methods, categories
```

One row per transaction, with a **signed** amount (negative = spending). The columns that aren't obvious:

| Column | What for |
|---|---|
| `raw_description` | The original text from the bank or the receipt. `description` holds the clean name |
| `transfer_id` | Joins the two legs of a transfer between my accounts |
| `statement_date` | The credit card's closing date, calculated |
| `file_hash` | The fingerprint of the source file, to recognize a repeated one |
| `categories.is_transfer` | Movements between my accounts: they don't count as spending |

Two working tables hold no financial data: `pending` (drafts waiting for a tap, 24 h) and `processed_updates` (messages already handled).

**Possible duplicate** = same amount and currency, date within ±3 days, and same payment method or one of the two empty. In messages and photos, also the same amount, day and payment method in **another currency**: the AI may have misread it.

## 5. Phases

| # | Phase | Status |
|---|---|---|
| 0 | [Groundwork](log/phase-0.md): services, Notion history, first measurements | ✅ |
| 1 | [Core](log/phase-1.md): database, text → transaction, category with ⭐ | ✅ |
| 2 | [Voice and photos](log/phase-2.md) | ✅ |
| 3 + 4 | [Bank statements and duplicates](log/phase-3.md) | ✅ |
| 5 | [Google Sheets](log/phase-5.md) | ✅ |
| 6 | [Production](log/phase-6.md): Docker, CI, Render + Neon | ✅ |
| 6b | **Opening it to others:** daily limits per person, `/demo` with made-up data, `/delete` and `/privacy` | ⏳ |
| 7 | **Evaluation:** category and reading accuracy with more samples, and metrics in the README | ⏳ |

**Limits planned for 6b** (the owner has none): per person and day, 15 messages, of which 5 with AI, 2 photos and 1 PDF. Among everyone, 20 messages with AI and 5 photos a day, and 10 users at most. Until then, the bot only answers the ids in `ALLOWED_USER_IDS`.

## 6. Out of v1

Questions in natural language, the products of each receipt, editing the Sheet and sending it back to the database, debts and loans, and WhatsApp.
