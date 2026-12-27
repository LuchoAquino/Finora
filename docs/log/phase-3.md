# Build log · Phases 3 and 4: bank statements and duplicates

> I send the bank's PDF, the bot reads it without AI, checks that it adds up and compares it with what I already logged. They go together because importing a PDF without detecting duplicates would count everything twice.

## 1. Five parsers, zero AI

A bank's PDF has digital text and a fixed layout: reading it with rules is exact and free.

| Bank | How it is read | How the sign is known |
|---|---|---|
| **BCP** | By the position of each word | The column: charges or credits |
| **BCP Credit** | By the position of each word | A `-` at the end of the amount = payment |
| **N26** | Line by line | It is printed |
| **BNP Paribas** | By the position of each word | The column: debit or credit |
| **Revolut** | Line by line | The running balance: if it goes down, money went out |

**Self-check:** opening balance + transactions read = printed closing balance, period by period. If it doesn't add up (the bank changed its layout, or the parser skipped something), the bot says so and **saves nothing**. With my real PDFs, every period of the 4 banks adds up.

**BCP's credit card has its own parser** (`bcp_card.py`): the PDF looks nothing like the savings one. It mixes soles and dollars, so each currency is checked separately. It also counts debt, not balance: a purchase adds and a payment subtracts, and the parser flips the signs. A purchase in euros comes out in dollars, as the bank charges it.

## 2. Checking first, importing is optional

The first version imported directly, and trying it out showed something important: **I sometimes combine several charges in one entry** (laundry −2 −2 −1 → "Washing −5"). Importing those charges counted them twice. Now the PDF produces a report first:

```
✅ match one to one
🧺 entries of mine that combine several charges      "Washing −5 = −2 −2 −1"
➕ in the bank, and I didn't log them
➖ I logged them, and the bank doesn't have them
[➕ Import the missing]   [👍 Done, import nothing]
```

If I import, the ones with a clear ⭐ are saved in a batch and only the doubtful ones arrive one by one.

## 3. The duplicate rule

**Same amount and currency, ±3 days, and same payment method or one empty.** It applies to everything: text, voice, photos and PDFs. The bot always shows both and asks.

- **One to one:** two identical charges can't match the same entry; the second one is new.
- **Same date first:** that way a match within ±2 days doesn't take the partner of the exact one.
- **Groups:** combinations of 2 to 6 charges that add up **exactly** to the entry, within ±10 days.
- **The same file:** recognized by its fingerprint, before spending an AI request.

**What I tried and removed:** suggesting "near matches" (another date, a similar amount, the opposite sign). The opposite sign is almost always a refund or a loan paid back: two different transactions.

## 4. The ⭐ in a batch

1. Fixed bank rules: fees and taxes → Bank fees; card payment → Credit card payments.
2. A transfer to my own name → Own transfer. My names go in `OWN_NAMES` in `.env`, not in the code.
3. My history. For transfers, only if the description is **identical**: fuzzy matching gave absurd categories, because a person's name says nothing about the expense.

## 5. `/undo` for a batch

Postgres gives the same `now()` to every row of a database transaction. So "the last thing I saved" is the rows with the most recent `created_at`: it works the same for an expense, a transfer or a whole batch, without new columns.

## 6. Accepted limits

- Transfers that arrive by PDF stay as two loose transactions. They add up to zero all the same.
- A PDF from another bank isn't recognized: the bot says so and saves nothing.
