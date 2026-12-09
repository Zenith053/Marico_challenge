# Where it breaks

We tried to break the prototype in two ways: by growing it ten times at a time up to 10 lakh shops, and by doing things to the call page that real life will do. This file lists what broke, why, what we fixed, and what is still open.

## How we tested scale

- **Shops:** made-up copies of Marico's 100 shops, with their purchase history shifted a few days and quantities by a few units. 500 shops per distributor, so 10 lakh shops have 2,000 distributors and 1 crore purchase rows.
- **History:** a month of calls in the database, with every shop called about every 14 days. 80% answer, 60% of those order, and 10% leave a note for the team. At 10 lakh that is 21 lakh calls.
- **Machine:** one laptop (12 cores, 14 GB), each run limited to 4.5 GB of memory and 10 to 15 minutes per step.
- **No AI or speech:** these runs test our own code and database only. The scripts are in `experiments/scale_before.py` and `experiments/scale_after.py`.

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
| **AI and speech limits** | Not tested at scale: every request costs money. 225 calls at once means about that many AI and speech requests in flight | Agree rate limits with the providers, spread calls over each shop's window, keep a second provider ready (one setting) |
| **Real phone lines** | Calls are simulated in the browser | A consent-based telephony provider |
| **Today's date** | The demo treats 20 Nov 2026, the data's date, as today | Use the real date once data is live |

## Capacity at 5 lakh

If every shop is called once every 14 days, that is about 36,000 calls a day. At 3 minutes a call over 8 calling hours, about 225 calls run at once. On one laptop MySQL saved 100 calls at once at 360 to 390 saves a second, and a whole call saves only a few times, so one database server has room to spare. Regions can each have their own when it doesn't.
