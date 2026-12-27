# Build log · Phase 5: Google Sheets

> The Sheet fills itself and looks like my Notion.

## 1. Postgres is the truth, the Sheet is a view

On every change, the bot **rewrites the whole tab** instead of editing single rows. It is a few hundred rows in one call, and in exchange the Sheet never drifts: if a write fails, the next one fixes it.

## 2. Connecting it

`/connect` gives an email address (the service account). An empty Sheet is shared with it as Editor, and `/connect <link>` builds the tabs and writes everything. There is no template to copy.

| Tab | Contents |
|---|---|
| **Transactions** | The same columns as Notion, plus a few hidden helper ones |
| **Summary** | Spending and income per month, and spending per month and category, in EUR |
| **By payment method** | Sum per method and currency, and spending per month and method |
| **Config** | `GOOGLEFINANCE` rates and the categories that are transfers |

The statistics are **Sheet formulas**: they update with the day's rate and can be changed without touching code. Transfers between my accounts are left out.

## 3. Three problems with the real Sheet

1. **`#ERROR!` in the formulas.** The API reads them in the Sheet's language, and in French or Spanish the arguments are separated with `;`. The bot writes a test formula and, if it fails, converts the commas.
2. **Ambiguous dates.** "12/01" is January in France and December in the US. They are written as a serial number, with a date format.
3. **Amounts with 7 decimals** when converting to EUR. Fixed with the cell format.

**Security:** data is written in `RAW` mode. A description that starts with `=` stays as text and never runs as a formula.

## 4. Syncing without getting in the way

```
I save or delete ──(3 s without more changes)──▶ a single write
```

Confirming 10 cards in a row triggers one write, not 10. It runs in the background: "✅ Saved" arrives instantly. If Google fails, it goes to the log and the database already has the data. `/sync` forces it and repairs the tabs.
