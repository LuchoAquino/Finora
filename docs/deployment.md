# Deploying Finora, step by step

The bot runs on **Render** and the database on **Neon**, both on their free plan. It is done once (~15 min); after that, every `git push` to `main` deploys itself if CI is green.

## 1. Neon: the database

1. Sign up at <https://console.neon.tech> on the **Free** plan.
2. Create a project: name `finora`, **Postgres 17**, region **AWS US East (Ohio)**. The region can't be changed later.
3. In the project's *Dashboard*, click **Connect** and copy the `postgresql://…` text with the copy button. It is pasted in step 2. It contains the password: don't share it.

## 2. Preparing the data (on my PC)

Stop the bot (Ctrl+C in `make bot`) and keep Postgres running (`make up`). Whatever is logged locally after this step doesn't reach production.

```bash
make prod-setup
```

It asks for the Neon URL and does three things: creates `secrets/prod.env`, creates the tables and copies the data. It compares rows and sums before confirming.

`secrets/prod.env` is not written by hand: the script copies the keys from `.env` and adds the Neon URL.

| File | What for | On GitHub? |
|---|---|---|
| `.env.example` | Template without values | Yes |
| `.env` | The bot on my PC, with the local database | No |
| `secrets/prod.env` | The bot on Render, with the Neon database | No |

## 3. Render: the bot

1. Sign up at <https://dashboard.render.com> **with GitHub**. The **Hobby** plan is free.
2. **New → Web Service** → connect the `finora` repo.
3. Fill in:

   | Field | Value |
   |---|---|
   | Name | `finora` |
   | Language | **Docker** |
   | Branch | `main` |
   | Region | **Ohio** (next to Neon) |
   | Instance Type | **Free** |

4. In **Environment Variables**, choose to import from a `.env` and paste **all** of `secrets/prod.env`. To open it:

   ```bash
   xdg-open secrets/prod.env
   ```

5. In **Advanced**: *Health Check Path* `/health` and *Auto-Deploy* **After CI Checks Pass**.
6. **Create Web Service**. The first deploy takes a few minutes. On start, the bot connects itself to Telegram.

**Test it** from the phone, with the PC off: `lidl 14.60 n26`.

## 4. Optional: keeping it awake

Render stops the service after **15 minutes** without use, and the next message takes **~1 minute**. Nothing is lost: Telegram retries and the drafts are in the database.

For it to always answer right away, create a job at <https://cron-job.org> (free) that opens `https://<your-service>.onrender.com/health` every **10 minutes**. A whole month awake is 744 hours, and Render gives 750: enough for **a single** free service in the account.

## Afterwards

| I want to… | How |
|---|---|
| Publish a change | `git push` to `main` |
| Publish a change with a new migration | First `make prod-migrate`, then `git push` |
| Change a key | Render → *Environment* |
| See the errors | Render → *Logs* |

## Local and production

| | Local | Production |
|---|---|---|
| Where it runs | My PC, while `make bot` is open | Render |
| Database | Postgres in Docker | Neon |
| Keys | `.env` | Render variables (copied from `secrets/prod.env`) |
| Messages | The bot asks Telegram (*polling*) | Telegram calls the bot (*webhook*) |
| What for | Trying out changes | Logging my expenses |

**Setting up local, just once.** Without this, the tests clash with production:

1. **A test bot.** In @BotFather, `/newbot`, and its token goes in `TELEGRAM_BOT_TOKEN` in `.env`. A Telegram bot can only listen in one place at a time; with two bots, both work at once. `secrets/prod.env` and Render keep the usual token.
2. **A test Sheet.** Every sync **rewrites the whole Sheet**, so the local database must not be connected to the real one. Before logging anything in the test bot: `/connect` with the link of another Sheet.

**Every change:** `make up` → `make bot` and try it with the test bot → `make lint` and `make test` → commit → (`make prod-migrate` if there is a new migration) → `git push`.

## What happens when the free plan runs out

Without a card on file, Render and Neon **don't charge: they pause** the service until the next month. So don't add one.
