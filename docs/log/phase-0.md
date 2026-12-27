# Build log · Phase 0: groundwork

> Before writing the bot: set up the project, check that the free services are enough, and answer with data the questions that could change the design.

## 1. The project

| Decision | Why |
|---|---|
| **`uv`** for dependencies | Fast, and `uv.lock` pins the versions: my PC, CI and production install the same thing |
| **`src/` layout** | It forces the package to be installed, so the tests check the same thing that runs in production |
| **`.env` + `pydantic-settings`** | Secrets never go in the code, and `SecretStr` keeps them from being printed in a log |
| **`data/private/` ignored by git** | My history and my PDFs live there. A public repo with them would be a privacy problem |
| **Postgres in Docker** | The same database as in production: no surprises when deploying |
| **`ruff`** | Style and common mistakes in milliseconds (`make lint`) |

## 2. `make check`: do the services respond?

It checks each service separately: Postgres, Telegram, Groq, Gemini and Google Sheets. If a key is missing, it says so and goes on with the rest.

The most useful part was reading **Groq's real limits** in the headers of a minimal request, because every source online said something different: **100 requests a day per model**. That gave the project one of its rules: spend AI only when it is needed.

## 3. What my Notion history said

With hundreds of transactions already logged by hand, I could measure before coding:

| Question | Answer | Decision |
|---|---|---|
| If I suggest the category I used most for that description, am I right? | There is similar history in 58% of cases, and there **it is right 82% of the time** | Suggest, but **always ask** |
| Does "same amount, same method and ±3 days" find duplicates? | It flags 1 in every ~18 transactions, and all of them were legitimate | **Ask**: merging on its own would delete real expenses |
| Can the two legs of a transfer be joined? | Yes, most of them | `transfer_id`; the loose ones stay loose |

The 82% was measured fairly: learning from the older transactions and testing on the recent ones. It is the mark to beat in phase 7.

## 4. Two facts about the bank

- **The credit card's cycle is calculated, not typed.** It closes on the 10th, or on the Friday before if that is a weekend. `billing.py` matches the 24 closing dates published by the bank over two years.
- **Money is stored as `Decimal`, never `float`.** With `float`, `0.1 + 0.2 = 0.30000000000000004`.
