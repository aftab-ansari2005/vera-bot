# Vera bot: magicpin AI Challenge submission

## Approach
**A deterministic composer that routes on the trigger.** `compose(category, merchant, trigger, customer)` sends each trigger kind to a handler. There are 25+ kinds, for example research digest, recall due, IPL match, competitor opened and chronic refill. Each handler knows what a strong message looks like at that moment. Handlers read facts **only** from the four pushed contexts and never invent a number, price, study or competitor. A self-check scans every message for numbers that don't appear in the inputs.

- **Decision quality:** each handler picks the sharpest signal in the context, not just the trigger. Some examples:
  - The IPL match is on a weekend. The category digest says weekend home matches underperform, so Vera advises skipping the dine-in promo and pushing delivery. It backs this with the merchant's own 180 delivery vs 95 dine-in orders.
  - A competitor's ₹199 cleaning is met with the dentist's review strength, not a price war.
  - A chronic refill for atorvastatin is cross-checked against the active atorvastatin recall.
- **Thin triggers:** generated triggers carry `{"placeholder": true}`. For these, the handler falls back to the merchant's strongest real signal: renewal under 14 days, a week-on-week dip, CTR vs peer, an unverified profile, or a missing offer. It still frames the message around the trigger kind and never makes up its details.
- **Voice:** salutation and register follow the category (`Dr. Meera` / clinical peer for dentists, `Ramesh ji` / precise for pharmacies, operator-to-operator for restaurants). Merchants who speak Hindi get a Hindi-English code-mix CTA. Customer messages follow `language_pref`. Category taboo words are filtered out.
- **One CTA, placed last.** It is a binary YES for action triggers, open-ended for curious-asks, and a 1/2 slot pick only for booking flows.
- **Consent:** customer-facing sends go `merchant_on_behalf` only when the customer has opted in. Otherwise Vera tells the merchant and doesn't contact the customer.

**Conversation router (`/v1/reply`):** a rule-based state machine.
- **Auto-replies:** caught by canned-text patterns (English and Hindi) or by repeated text, counted per merchant. Vera nudges the owner once, then ends.
- **Intent:** "ok let's do it" or "haan kar do" switch it straight to action mode with no more qualifying questions.
- **Exits:** STOP or spam ends the conversation and suppresses future sends. Abuse gets one apology plus an easy exit. "Not interested" ends it politely, and "busy" or "later" waits.
- **Off-topic:** a request like GST filing gets an honest no and a return to the open thread.
- **Language:** detected per turn.
- **Repeats:** Vera never sends the same text twice in a conversation.

**Tick planner:**
- Runs only the triggers the judge lists as active, in urgency order.
- Sends one message per recipient per tick and never repeats a `suppression_key`.
- Skips customer triggers until that customer's context has arrived.
- Sends at most 20 actions.

Context versions are idempotent: the same version is a no-op, a lower version returns 409, and bad input returns 400.

## Model choice
The composer and router use **no LLM**. They are deterministic and take milliseconds, so timeouts can't happen, and the judge's main fail case (made-up facts) is designed out. An optional Claude call (`ANTHROPIC_API_KEY`, temperature 0, cached) answers open merchant questions only. Each answer is checked so it can only use numbers from the context, and the bot falls back to a rule-based reply if the check fails.

## Tradeoffs
- Templates trade some fluency and variety for zero hallucination and full control over the facts. Long-tail phrasing is less natural than an LLM's would be.
- Some suggestions are derived values, and each is labeled as a draft: the corporate-thali tier prices (₹139/₹129/₹119 off the ₹149 retail price), churn × members, and days to a deadline.
- Without real slots or prices in a payload, customer messages stay generic rather than quoting a time or discount.

## What extra context would help most
1. Merchant availability (open slots) and a per-merchant service price list.
2. A review count and rating per merchant, so milestone and reputation messages don't need fallbacks.
3. Real payloads on generated triggers (theme, competitor, festival).
4. The merchant's last few Vera conversations, so Vera can avoid re-pitching the same idea.
