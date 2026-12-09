// here i will list down all decision we took so far

## 1. When to call a shop

**Decision:** call when his products are about to run out, or when he is overdue for an order, whichever comes first.

**Why:** waiting until he is overdue could mean his shelf is already empty. But the run-out date is only an estimate, so the overdue check catches shops it misses.

## 2. Estimating what he has left

**Decision:** estimate his stock from his last order and average sales, and label each product likely low, not sure or fine. If he tells us the real count, we use that.

**Why:** we can't see his shelf. The labels let the agent sound confident only when the data supports it, and ask when it doesn't.

## 3. Separate logs for building and live calls

**Decision:** keep two logs, one for building and one for live calls.

**Why:** building needs a lot of detail, which would bury the important events on a live call.

## 4. What to suggest and how much

**Decision: one priority list, at most 3 names at once.** Low products come first, then those running out before his next order, then one new product.
**Why:** products run out on different days, so one call should cover as much as possible without a long list of names.

**Decision: suggest a number only for low products, or when he asks us.** Otherwise he decides.
**Why:** suggesting full quantities of products he still has would overstock him.

**Decision: the distributor's stock decides how much we suggest.** When there's plenty, we suggest a little more than usual. When it's short, we suggest his fair share.
**Why:** we want products available to as many shops as possible, instead of overselling to a few.

**Decision: never refuse his number if the distributor has the stock.** We suggest once and don't bargain.
**Why:** to protect the relationship. His order is certain, while other shops' need is only our estimate. In our simulation, refusing him barely improved availability.

> **Note for later:** rather than asking, should we suggest? For example, "9 bhej doon?" (shall I send 9?) instead of "kitna chahiye?" (how many do you want?).

## 5. Prepare before the call

**Decision:** give the agent the shop's details and suggestions before the call. During the call, it uses tools only when something changes or must be checked.

**Why:** each tool call adds delay, and a slow agent doesn't sound natural.

## 6. One new product on every order call

**Decision:** mention one product he has never bought, from a category he already buys. If he tries it, we ask how it sold on the next call.

**Why:** it grows the range he sells, and staying within his categories keeps it relevant.

**Why not embeddings:** we tested similarity matching, and it did no better than a random guess on this data. With only 20 products, the category rule is simpler and easy to explain.

> **Review later:** if he says "bas" (that's all) before hearing the new product, we still mention it once. Check in the shopkeeper trials whether this feels pushy.

## 7. A database for each customer's history

**Decision:** store what he bought, what we recommended and what he said in a database: SQLite for the prototype, MySQL for the real product (see 13). Excel is only the starting data.

**Why:** without it, the agent forgets everything after each call, and two shops could be sold the same stock.

## 8. Call earlier, not only when a lot is low

**Decision:** call once his low products are worth a quarter of his typical order, starting with the shops that have the most sales at risk. After an order, leave him alone for a quarter of his usual gap.

**Why:** in our simulation, this kept 87% of products on the shelf, against 84% if we wait for half an order, for about one extra delivery a month. Chasing availability alone reached 92%, but needed over 3 times as many deliveries.

## 9. Remember what he couldn't get and how he reacted

**Decision:** save the products he asked for but couldn't get, his mood and his important words. When a product is back, the next call starts with it, and he is put slightly ahead of other shops.

**Why:** he feels heard, and the boost is small so that other shops don't lose out.

## 10. Call less if he finds our calls too frequent

**Decision:** wait longer between calls and suggest a little more each time. Once he orders without complaining about the calls, go back to normal step by step.

**Why:** it protects the relationship without leaving him short of stock.

> **Review later:** the size of the steps is our guess. Adjust it after the shopkeeper trials.

## 11. How many to try of a product he has never bought

**Decision:** what shops of his size sell between two of his orders, limited by his fair share and his usual order value. We say it only if he asks.

**Why:** we have no sales of his own to go by, and a first order that doesn't sell costs us his trust.

**Why not a trained model yet:** we tested linear models, decision trees and neural networks on 1,000 known cases, and none was meaningfully better than this simple rule. Our largest network memorised the data: it was off by 0.2 pieces on cases it had seen, but by 1.9 on new ones, against 1.8 for the rule. The limit is the data, not the model.

**At scale:** every call records what we suggested, what he took and how it sold. Once there is enough real data, we train one model for all products, and switch only when it beats the rule on the same test.

## 12. Any AI can be switched in with one setting

**Decision:** every AI plugs into one interface. Gemini, Sarvam and DeepSeek can be swapped with a setting, and most other services need only one line.

**Why:** free Gemini was often slow and sometimes overloaded, while Sarvam's own AI answered about 30 times faster in our test. Not being tied to one provider lets us choose on speed, cost and Indian-language quality, and keep a backup ready. Our order checks sit outside the AI, so they protect the order whichever AI is used.

## 13. MySQL when many calls run at once

**Decision:** the same code runs on SQLite or MySQL, chosen by one setting. SQLite stays the default for the demo and the tests; MySQL is for real use. A call locks only the rows it changes: its own shop's records, and its distributor's stock of the products ordered while it saves.

**Why:** SQLite locks the whole file for each write, so with 100 calls at once a quarter or more of saves failed, even with 1,000 shops. On MySQL, calls to different shops never wait for each other, and two calls still can't sell the same last units. MySQL also stayed fast at 5 lakh shops, where SQLite slowed down even for a single call.

**Consequences:**
- **A server to run.** MySQL has to be started, backed up and watched, and it can be unreachable. The demo stays on SQLite so anyone can run it without setup, and a call that can't reach the database is refused with the reason instead of starting.
- **Row locks can deadlock.** Two orders can each hold stock the other needs. Every call locks stock in the same order, and a save that MySQL stops is run again.
- **Several call servers can share one database.** So which shop is on a call is kept in the database, not in one server's memory, and two servers can't call the same shop.
- **Two databases to support.** Their SQL differs in places, so every change is tested on both.

**Other options:** PostgreSQL would do the same job; we chose MySQL as asked. Keeping SQLite with longer waits works for a pilot, but calls then queue for one lock (17 s at 100 calls).

## 14. A call reads only its distributor's shops

**Decision:** when a call starts, it reads the saved history of its own distributor's shops (about 500), not of every shop.

**Why:** reading every shop took 3 s at 10,000 shops, 3 minutes at 1 lakh, and ran out of memory at 10 lakh. A call needs only its own shop and the shops that share its distributor's stock.

**Other options:** keeping every shop in memory and updating it as calls end is faster still, but breaks with several servers. A cache such as Redis adds a service to run.

## 15. Split the work by distributor for 5 lakh shops

**Decision:** the nightly call list and the call servers work one distributor at a time, so each piece is the size of the pilot. Shop, product, history and stock data can live in the database and be read one distributor at a time; the demo still reads the workbook.

**Why:** a workbook holds at most 10 lakh rows, and 5 lakh shops have about 50 lakh purchase rows. One process holding every shop needed 3 GB at 5 lakh and ran out of memory at 10 lakh; one distributor needs a few MB, and distributors can run side by side.

**Other options:** a bigger server delays the limit but doesn't remove it. Splitting by city or language also works, but stock belongs to a distributor, so that is the natural line.

## 16. A call shows in the history only once it is over

**Decision:** the History tab lists finished calls with their bill, notes and conversation, newest first.

**Why:** a call in progress can still change its order, so a bill shown during the call could be wrong.

