# Where it breaks

We tried to break the prototype in two ways: by growing it ten times at a time up to 10 lakh shops, and by doing things to the call page that real life will do. This file lists what broke, why, what we fixed, and what is still open.

## How we tested scale

- **Shops:** made-up copies of Marico's 100 shops, with their purchase history shifted a few days and quantities by a few units. 500 shops per distributor, so 10 lakh shops have 2,000 distributors and 1 crore purchase rows.
- **History:** a month of calls in the database, with every shop called about every 14 days. 80% answer, 60% of those order, and 10% leave a note for the team. At 10 lakh that is 21 lakh calls.
- **Machine:** one laptop (12 cores, 14 GB), each run limited to 4.5 GB of memory and 10 to 15 minutes per step.
- **No AI or speech:** these runs test our own code and database only. The scripts are in `experiments/scale_before.py` and `experiments/scale_after.py`. AI and speech are measured separately, in [AI and speech at scale](#ai-and-speech-at-scale).

## What broke at each step

| Shops | What broke first | Before the fixes | After |
|---|---|---|---|
| 1 thousand | 100 calls at once: SQLite locks the whole file for each write | 26% of saves failed with "database is locked" | MySQL: 0 failed |
| 10 thousand | Each call start re-read the saved history of every shop | 2.9 s before the call could start | 0.15 s |
| 1 lakh | Call start; the page's list of today's calls; the workbook is as big as a sheet allows | 175 s; 6.6 s; about 2 min to load (worked out from 50,000) | 0.34 s; 0.07 s; (workbook still open, see below) |
| 5 lakh | Call start; today's list | over 10 min; 211 s | 0.30 s; 0.3 s |
| 10 lakh | Every shop's history in one process; one call's saves | out of memory; 2.5 s | 0.6 s; 0.07 s |

## Each problem and its fix

1. **One lock for the whole database (SQLite).** With 100 calls at once, 26% to 88% of saves failed, and calls couldn't even open the database, because opening it wrote the stock rows.
   *Fix:* the same code now also runs on MySQL, which locks only the rows a call changes. An order locks its distributor's stock of the products ordered, in SKU order, so two calls never sell the same last units and never wait for each other in a circle. Opening the database writes nothing. SQLite, still the demo default, now waits 30 s instead of failing.
   *Result:* 100 calls at once, 500 saves, 0 failed, the slowest 0.4 s (1 lakh and 5 lakh shops).

2. **Each call re-read every shop.** Building a call's plan merged the whole call history into memory, with three database queries for every past call.
   *Fix:* a call reads only its own distributor's shops (they share its stock, which fair shares need), with a few bulk queries instead of three for every past call.
   *Result:* call start on MySQL takes 0.34 s at 1 lakh, 0.30 s at 5 lakh and 0.6 s at 10 lakh. SQLite needs 5.4 s for the same read at 5 lakh, because it doesn't use the shop index well for it, and its nightly list would take 90 minutes on one process against 4.6 on MySQL: more reasons MySQL is the database for scale.

3. **Slow lists on the page.** Today's calls and "has he answered" searched every call.
   *Fix:* indexes on calls by shop and by day, and on notes by call.
   *Result:* the list went from 211 s to 0.3 s at 5 lakh and from over 10 minutes to 0.6 s at 10 lakh; one call's saves from 2.5 s to 0.07 s at 10 lakh.

4. **Everything in one process.** Holding every shop's history at once needed 3.2 GB at 5 lakh and ran out of memory at 10 lakh.
   *Fix:* the nightly call list works one distributor (500 shops) at a time, so memory stays that of the pilot and distributors can run side by side.
   *Result:* one distributor takes about 0.3 s, so 1,000 distributors (5 lakh shops) take 4.6 minutes on one process and under half a minute across 12; 2,000 distributors (10 lakh) take 15.6 minutes, or about 1.3 across 12 (worked out from timing 20 distributors). Reading every shop at once still worked at 5 lakh on MySQL, but took 133 s and 3.9 GB, and didn't finish at 10 lakh.

5. **Deadlocks under load (MySQL).** In the first MySQL run, 1 save in 500 was stopped by MySQL to end a deadlock.
   *Fix:* "read committed" mode, which locks the rows written rather than the gaps around them, and every saving step runs again if MySQL stops it.

6. **Two servers could call the same shop.** Which shop is on a call was kept in each server's memory.
   *Fix:* the database holds a claim for each shop on a call. It is freed when the call ends, or after 30 minutes if a server stopped mid-call.

7. **A message that isn't JSON ended the call.** *Fix:* it is ignored.

8. **Without the database, a call crashed before saying why.** *Fix:* the call is refused with the reason, and the lists answer "503: the database can't be reached".

The fixes are covered by tests, which run on SQLite and on MySQL (`MARICO_TEST_MYSQL=1 pytest`).

## Still open

| What | Where it starts to hurt | What we would do |
|---|---|---|
| **The workbook as the source of shops and history** | Loading takes 1 s for 1,000 shops, 13 s for 10,000 and 66 s for 50,000. A sheet holds at most 10,48,576 rows, so 1 lakh shops (10 lakh purchase rows) is the limit and 5 lakh cannot fit | Built: `python -m sales_brain.master import` puts the data in the database, and `master.load_part` reads one distributor through the same checks: 0.06 s for 500 shops out of 1 lakh, against about 2 minutes to load a workbook of 1 lakh. Still to do: the call page and nightly list reading from it, and Marico's systems filling it instead of a workbook |
| **"What similar shops sell"** for a new product's trial quantity | It looks at every shop of the same size on each call: a call's plan takes 0.1 s at 1 lakh, 0.3 s at 5 lakh and 0.7 s at 10 lakh | Work it out once a night per segment |
| **AI and speech limits** | Requests per minute run out before tokens do: our current Sarvam account allows about 15 calls at once, and 225 calls at once make about 740 AI requests a minute. See [AI and speech at scale](#ai-and-speech-at-scale) | The Business plan, one request budget shared by all servers, AI requests on their own threads, retries spread out in time |
| **Real phone lines** | Calls are simulated in the browser | A consent-based telephony provider |
| **Today's date** | The demo treats 20 Nov 2026, the data's date, as today | Use the real date once data is live |

## Capacity at 5 lakh

If every shop is called once every 14 days, that is about 36,000 calls a day. At 3 minutes a call over 8 calling hours, about 225 calls run at once. On one laptop MySQL saved 100 calls at once at 360 to 390 saves a second, and a whole call saves only a few times, so one database server has room to spare. Regions can each have their own when it doesn't.

## AI and speech at scale

The runs above leave out the AI and speech services. Here we measured what one call asks of them, then worked out what 5 lakh shops would ask, at 36,000 calls a day and 225 at once (see above).

**How we measured:** we replayed the 19 scenario calls with the free practice AI, rebuilt every request DeepSeek would get, and counted its tokens with DeepSeek's public tokenizer. Then one paid call on DeepSeek through Sarvam (8 requests): Sarvam's own counts were within 3% of ours. Prices and limits are from Sarvam's pricing page, read on 10 Dec 2026.

### What a call uses

- **Tokens:** each AI request is about 7,000 tokens, and about 6,500 of them are the same on every request of a call: the rules, the tool descriptions and the shop's brief. The conversation itself adds only 100 to 1,300 by the end. A call makes about 10 requests, so about 69,000 tokens in and 550 out.
- **Reuse:** Sarvam reused 86% of the input on the paid call, everything after the first request, at a fiftieth of the price. That call cost ₹0.15 instead of ₹0.81.
- **Speaking:** one request per sentence, about 13 sentences a call.
- **Languages:** Hindi in Devanagari takes 2.6 times as many tokens per letter as English letters. The rules are in English, so only the conversation grows.

At 225 calls at once, that is about 740 AI requests a minute (5 million tokens) and 1,000 speaking requests a minute.

### What runs out first: requests per minute

Sarvam limits each account by requests per minute, not by tokens:

| Sarvam plan | AI requests a minute | Calls at once, AI | Speaking requests a minute | Calls at once, speaking |
|---|---|---|---|---|
| Pay as you go (ours now) | 50 | 15 | 150 | 33 |
| Pro | 200 | 61 | 200 | 44 |
| Growth | 1,000 | 305 | 1,000 | 222 |
| Business | 2,000 | 609 | 4,000 | 886 |

So our current account handles about 15 calls at once. 5 lakh shops need the Business plan: on Growth, speaking runs out at 222 calls, with no room for busy hours or retries. Tokens decide the cost and the speed, not how many calls fit.

**Cost per call** (Growth rates): AI ₹0.18 (measured, with reuse), speaking ₹1.61, listening ₹1.23 for 3 minutes. About ₹3 a call, or ₹1.1 lakh a day at 5 lakh shops; speech is 94% of it.

### Slow answers spread (worked out from the code, not load-tested)

- **Every turn waits in line:** he stops, 0.5 s of silence, an AI request, a second one if a tool ran, then the first sentence is spoken. The AI took 0.4 to 0.8 s on the paid call, and 2.1 to 2.8 s at worst in earlier runs. A call makes about 24 requests to Sarvam, so if 1 in 100 is slow, 1 call in 5 has a long pause.
- **One slow service stalls a whole server:** a server runs every AI request and every 100 ms of microphone audio on the same 16 threads. An AI request holds its thread for up to 30 s, and also while it waits to try again. At 225 calls about 9 threads are busy with the AI; if it slows to 1.3 s a request, all 16 are, and no call's audio reaches the listening service. Shopkeepers then repeat themselves and the page fills the silences, which makes more requests. A server holds about 420 calls while requests take 0.7 s, 146 at 2 s, and about 10 once they time out.

### Everyone at once

1. **Retries in step:** after "too many requests", every call waits the same 1, 3 and 6 s, so they all try again together and are refused again, and each try counts against the limit. One turn can wait up to 130 s.
2. **The calling window opens:** starting 225 calls together sends 225 AI requests in one second, a quarter of Growth's minute, and the first request of a call is never reused.
3. **The service comes back after an outage:** every waiting turn fires at once, and the retries above follow.
4. **The same stock rows:** the nightly list is built one distributor at a time. Calling one distributor's shops together would make their orders queue on the same stock rows, up to 30 s each. Not tested yet.
5. **Database connections:** one per call. MySQL allows 151 by default; our setup allows 500.

### What we would do

| Problem | Fix | Status |
|---|---|---|
| The request limit | The Business plan, and one request budget shared by all servers; calls start only as fast as the budget allows | With telephony |
| One slow service stalls a server | AI requests on their own threads, so audio never waits behind them | Proposed |
| Retries in step, 130 s turns | Random waits, a 10 s timeout and 15 s in all per turn, then a filler line and the second AI (already one setting) | Proposed |
| The calling window | Start calls at the pace the budget allows, mixing distributors | With telephony |
| Cost | Keep the repeated part of each request identical so it is reused; stream speech over one connection a call instead of a request a sentence | Later |
