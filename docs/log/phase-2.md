# Build log · Phase 2: voice and photos

> I dictate an expense, or send a photo of a receipt or a bank screenshot, and the bot proposes the transactions.

## 1. Three inputs, one path

```
🎙 audio ──▶ Whisper ──▶ text ─┐   (the bot shows what it understood: 🎙 “…”)
✍️ text  ──────────────────────┴──▶ the path from phase 1
📷 photo ──▶ vision model ──▶ receipt    → 1 transaction: the total
                               screenshot → 1 transaction per row
                               other      → nothing
              ▼
   "I read 7 transactions · 💳 BCP Credit (the image says ****1234). Are the payment method and the currency right?"
   [✅ Yes] [💳 Method] [💱 Currency] [❌ Discard]        ← one tap per photo, not one per row
              ▼
   the usual cards with their ⭐
```

## 2. The lesson of this phase: the model transcribes, the code decides

The first version asked the model for the receipt's total, and it failed in different ways: it took "Total Promotion" (the savings) as the total, or read "$" as soles because the screenshot came from a Peruvian bank. **Changing the prompt moved the problem around instead of solving it.**

The solution was to split the work:

- **The model copies** what it sees, without interpreting: the currency symbol as printed and every line of totals with its label.
- **The code decides** with fixed, tested rules: "$" is always USD; the total comes from the card slip, then from "à payer", then from "total", and never from promotions, VAT or change.

Copying is stable for a vision model. Interpreting is where it goes wrong.

## 3. The payment method, from the firmest clue to the weakest

1. What I write in the photo's caption.
2. The last 4 digits printed (registered with `/method`).
3. "ESPÈCES" / "EFECTIVO" / "CASH".
4. What the AI guessed.

The first three are facts and the code resolves them. The bot always says **why** it chose a method.

**The currency** is read row by row, from the printed symbol, so one screenshot can mix soles and dollars. The model still copies it wrong now and then (once it read a whole dollar screenshot as soles, and couldn't be made to repeat it), so there are three safety nets: without a symbol, the payment method's currency is used and not the model's guess; **💱 Currency** corrects the whole photo with one tap; and a row already saved in another currency is reported as a possible duplicate.

## 4. Limits that showed up

| Limit | What the bot does |
|---|---|
| Groq accepts ~2 photos per minute | It handles them **one at a time** and, if Groq asks for a few seconds, it waits and retries |
| ~40–50 photos a day | Once used up, it moves to Gemini |
| Whisper makes up sentences for empty audio | It always shows what it understood before proposing anything |
| A screenshot doesn't show the year | The most recent one that isn't in the future is used |

## 5. Measurement

`make eval-photos` runs my photos through the same code as the bot and compares them with answers annotated by hand. In the last full run (5 photos, 16 transactions) it got **16 out of 16** right on date, amount, currency and payment method. That is few photos: measuring with more is left for phase 7.

## 6. Privacy

The photo and the audio are downloaded to memory, sent to the AI and discarded. Only the photo's **SHA-256 fingerprint** stays: it can't rebuild the photo, but it does recognize it if it arrives again.
