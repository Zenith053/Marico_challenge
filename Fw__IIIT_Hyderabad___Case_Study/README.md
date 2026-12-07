# Marico AI Telecalling Agent

An AI sales agent that calls a General Trade retailer, talks in their language, recommends Marico products, and captures a confirmed order.

**Status:** building the sales brain. Steps 1 to 4 of 7 are done; step 5 is next. This file tracks the build steps, the design decisions so far, the rules we must follow, and what is still open.

## Sales brain build steps

| Step | What we build | How to check it | Status |
|---|---|---|---|
| 1. Data loader | Reads the sheets and reports missing or mismatched data | 100 shops, 20 products, 1,000 purchase records, 200 stock records | **Done** |
| 2. Shelf estimate | Stock left and days until it runs out, per product | Nihar 200 ml at Friends Provisions shows about 1 left | **Done** |
| 3. Suggested order | Quantity per item, based on the shop's needs and fair share of the distributor's stock, with a reason | Friends Provisions shows 11 Parachute 500 ml (₹1,936) and 5 Saffola Gold 1 litre | **Done** |
| 4. Cross-sell | One suitable extra product, or none | Friends Provisions gets Livon | **Done** |
| 5. Call list | Who to call today, in which slot and order | The 3 do-not-call shops never appear | **Next** |
| 6. Live checks | Stock, price and quantity checks for the voice agent to use | Asking for 500 units when 134 are in stock is refused | To do |
| 7. Call memory | Saves refusals, callbacks, complaints and do-not-call requests | A shop that says "don't call" drops off the list | To do |

## Surprise scenarios in the final demo

In the final demo, we get **three randomly selected scenarios** we haven't been told about in advance, and the agent must handle them live. The brief (Part E, section 6) lists these six:

| Scenario | What it tests | What our agent should do | Related test |
|---|---|---|---|
| Retailer switches from Hindi to English | Multilingual adaptability | Switch language and carry on without losing the order | CS05 |
| Retailer asks for an out-of-stock product | Inventory integration | Say it's unavailable and offer a relevant in-stock alternative, without pressure | CS03 |
| Retailer complains about an incorrect previous order | Contextual reasoning | Acknowledge it, record the complaint and escalate it | CS06 |
| Retailer changes an order quantity midway | Order-state management | Update the order and confirm only the latest quantity | CS04 |
| Retailer asks for 10 boxes instead of 10 pieces | Unit and quantity understanding | Ask how many pieces they want; never guess the box size | CS07 |
| Retailer refuses an order but agrees to a callback | Conversational intelligence | Accept the refusal, save the callback time and create no order | CS02, CS09 |

The three we get may not come from this list, so we prepare for all 19 scenarios in the `Call_Scenarios` sheet, and for combinations such as a language switch during a quantity change.

## Design decisions

### 1. The AI handles conversation; code handles facts and rules

The language model understands the retailer and phrases replies. Ordinary code looks up products, checks stock, calculates prices and totals, and saves the order.

**Why:** a language model can state a wrong price or stock figure with confidence. Keeping these in code makes them accurate and testable.

**Trade-off:** the model has to call our code during the conversation, which adds some work and a little delay.

### 2. Build and test in text before adding voice

Build order:

1. Data loading and order rules
2. Text-chat agent
3. Voice (speech-to-text and text-to-speech)
4. Testing against all supplied scenarios
5. Architecture, business logic, impact and roadmap write-up

**Why:** in text, a failure points to the conversation or order logic. With voice added, it could also be a speech recognition error.

**Trade-off:** voice problems such as delay and interruptions show up later, so step 3 needs enough time.

### 3. Hindi and English first

Get these two working very well, then add one or two regional languages.

**Why:** Hindi is the largest language group in the data (30 of 100 retailers), and switching from Hindi to English is a listed test scenario.

**Trade-off:** the data has 10 preferred languages, so the first version will not serve every retailer in their own language.

### 4. Treat 20 November 2026 as "today" for data calculations

**Why:** the stock snapshot has this date. Using the real date would make every retailer look overdue for an order.

### 5. Use the supplied scenarios as the acceptance test

Each scenario in `Call_Scenarios` has its own pass criteria, and the agent should meet all of them before the demo.

**Why:** the final demo includes three surprise scenarios, and the examples in the brief closely overlap with this sheet.

### 6. Do not use Sharma Traders (R001) as the demo retailer

**Why:** R001 is marked do-not-call, even though the sample conversation in the brief is with a "Sharma ji".

## Rules set by the brief

These are requirements, not choices.

| Area | Rule |
|---|---|
| Stock | Check the retailer's mapped distributor. Never recommend or accept more than the available stock. |
| Price | Calculate order value with `Distributor_Billing_Price_INR`. MRP is for reference only. |
| Confirmation | Read back the full order and get an explicit yes. If anything is corrected, read it all back again. |
| Unclear requests | Ask about unclear products, pack sizes, units or quantities. Never guess. |
| Discounts | Never invent or promise one. |
| Privacy | Do not reveal purchase history if the wrong person answers. |
| Consent | Respect do-not-call flags, and record new requests not to be called. |
| Escalation | Record complaints, callbacks and requests for a human. |
| Calling | Simulate calls, or use an approved, consent-based setup. |

Each saved order must include the retailer ID, distributor ID, SKU, quantity, order value and confirmation status.

## Data notes

Source: `Marico_Synthetic_Data.xlsx`. All records are fictional.

| What we found | How we handle it |
|---|---|
| No box-to-piece conversion is supplied | Ask the retailer for the quantity in pieces |
| Saffola Gold comes in 1-litre and 5-litre packs | Confirm the pack; with 1-litre packs, 10 litres = 10 units |
| No restocking dates or quantities are supplied | Assume the distributor's current stock must last 14 days, and never promise a restocking date |
| The workbook's README sheet says 20 scenarios, but there are 19 | Test all 19 |
| The workbook's README sheet says 100 inventory rows, but there are 200 | Use all 200 (10 distributors × 20 SKUs) |

## Open decisions

- **Technology:** language model, speech-to-text, text-to-speech and backend (data storage is decided, see `Design Decisions.md`)
- **Call channel:** browser-based simulation or an approved telephony setup
- **When to call:** the two triggers are decided (see `Design Decisions.md`); still open is how much must be running low to make a call worthwhile
- **What and how much to recommend:** decided (see `Design Decisions.md`); still open is the agent's exact wording
- **Escalation:** what triggers a handover beyond complaints and direct requests for a human
- **Regional languages:** which one or two to add after Hindi and English
- **Scale:** the approach for reaching 5 lakh outlets a day
