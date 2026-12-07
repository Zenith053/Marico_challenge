// here i will list down all decision we took so far

## 1. When to call a shop

**Decided:** 7 December 2026

We call a shop on **whichever of these comes first**:

1. **About to run out (main reason):** its products are likely to finish soon.
   Call by: run-out date − delivery time
2. **Overdue (backup):** it has gone past its usual gap between orders, plus a buffer.
   Call by: last order date + usual gap + buffer

**Why both:** waiting until a shop is overdue could mean its shelf is already empty. But the run-out date is only an estimate, so the overdue check catches shops it misses.

**How we work it out**

- Daily sales = `Average_Monthly_Quantity_Units` ÷ 30
- Run-out date = last order date of that product + (last order quantity ÷ daily sales)
- Usual gap = `Purchase_Frequency_Days`

**Starting values (our assumptions, can be changed)**

- Delivery time: 2 days
- Buffer: 20% of the usual gap

**Still to decide:** how much must be running low to make a call worthwhile.

## 2. How we estimate what a shop has left

**Decided:** 7 December 2026

Stock left = last order quantity − (daily sales × days since that order), never below zero.

Sales may be slower or faster than average, so each product gets one of three labels. "Low" means it will be gone before a delivery could arrive.

| Label | Meaning | What the agent does |
|---|---|---|
| **Likely low** | Low even if sales were slower | Leads with it |
| **Not sure** | Low only if sales were normal or faster | Asks how much is left |
| **Fine** | Not low even if sales were faster | Mentions it only if it will run out before his next order (decision 4) |

If the shopkeeper tells us how much is left, that replaces our estimate.

**Why:** we can't see the shelf. The labels let the agent sound confident only when the data supports it.

**Starting values (our assumptions, can be changed)**

- Slower/faster sales: 20%
- Delivery time: 2 days, as in decision 1

## 3. Separate logs for building and for live calls

**Decided:** 7 December 2026

| | Build log | Live log |
|---|---|---|
| **File** | `logs/build.log` | `logs/live.log` |
| **What goes in** | Data loading, checks and calculations | What happens on calls, plus errors and crashes |
| **Used for** | Finding problems while we build | Following calls and finding problems when the agent is live |
| **Format** | Plain text | One JSON record per line, with a call ID |

When the agent is live, the build log keeps only warnings and errors. Build messages never go into the live log.

**Why:** building needs a lot of detail, but that detail would bury the important events on a live call. The call ID lets us pull out everything that happened on one call.

**Starting values (can be changed)**

- Live log: a new file each day, with 30 days of older files kept
- Build log: a new file after about 2 MB, with the last 3 older files kept

## 4. What to suggest and how much

**Decided:** 7 December 2026

**Quantity:** suggest the **larger** of these two, up to the distributor's available stock:

- **Until next order:** daily sales × usual gap between orders
- **Usual quantity:** average of the last two orders

We don't suggest less than the shop's usual quantity unless the distributor has less in stock. If the product is out of stock, we don't suggest it. If the shopkeeper tells us he has plenty, we don't push it.

**Products:** make one priority list of everything he needs before his next order, and say **at most 3 names at once**. The 3 is a limit on each set, not on the list.

| Order on the list | Which products |
|---|---|
| 1. Already low | One of his preferred brands first, then likely low before not sure, then the highest value |
| 2. Running out before his next order | The earliest first |
| 3. Something new | One product he has never bought (decision 6) |

**How we go through the list**

- **Set 1:** up to 3 low products, one at a time, **with a quantity**. Stop the set early once it reaches his typical order value, but include at least one if anything is low. For "not sure" products, ask how much is left first (decision 2).
- **Later sets, at "Aur kuch?" (anything else?):** up to 3 **names only**. The quantities are ready if he shows interest.
- **Two sizes of one product:** say the name once, then settle the size. In set 1, ask about the other size straight after.
- **Skip** anything he or the agent has already brought up.
- **Stop** going through the list when he says "bas" (that's all).

**Why a list:** products run out on different days, so one call should cover as much as possible. In our simulation, the list gave orders about 18% bigger with about 10% fewer calls than mentioning only a few low products. The gain nearly disappears if he often says "bas" early, so the most important products must come first. The simulation uses assumed answers, not real calls.

**Wording**

- Give one number with a true reason. Don't compare it with last time ("you took 5, take 8 now?").
- If he asks what he took last time, tell him.

**His answer**

- We suggest a number once. His number is final, whether smaller or larger: say okay, note it and ask if he wants anything else.
- No bargaining over quantity, and never invent or promise a discount.
- If there isn't enough stock, say how many are available and ask if that works.
- If the number or unit is unclear ("a few more", "2 boxes"), ask for the exact number of pieces.
- When he says that's all, mention the new product once if he hasn't heard it (decision 6, **review later**). Then read back the order and ask him to confirm.

**Why:** we want to increase sales without being pushy. In our test on the 97 shops we can call, "until next order" alone suggested far too little for our best customers, because shops don't buy every product in every order. Taking the larger number raised 78 of 656 suggestions by 1 to 3 units, and no low product would leave a shop with more than 45 days of stock.

**Watch out for overstocking:** products that run out later still have some stock left, so the full quantity lasts longer. For 45 of these 178 suggestions it would last more than 45 days, and up to 62. He only hears the name at first, and his number is final.

**Still to decide:** the exact wording, including how to bring up the extra products at "Aur kuch?".

> **Note for later:** rather than asking, should we suggest? For example, "9 bhej doon?" (shall I send 9?) instead of "kitna chahiye?" (how many do you want?).

## 5. Prepare before the call, use tools only for changes and checks

**Decided:** 7 December 2026. **To be built later**, with steps 6 and 7.

**Before the call:** give the agent the shop's details, suggestions, quantities and reasons upfront, so it can start talking without calling a tool.

**During the call:** use tools only when something changes or must be checked. Planned tools:

| Tool | Used when he says |
|---|---|
| `update_shelf` | "I still have 5 left" |
| `find_product` | "What does the small Parachute cost?" |
| `set_item` | "Send 8" or "make it 15" (checks stock and updates the order) |
| `read_order` | "That's all" (returns the exact items and total) |
| `confirm_order` | "Yes, confirm it" |
| `log_outcome` | "Call me later", a complaint, or "don't call again" |

- Load the data once at startup and keep it in memory. Never read Excel during a call.
- Lock each call to one shop. The AI doesn't choose the shop ID, so it can't reveal another shop's history by mistake.

**Why:** our own code is fast (about 0.08 ms to prepare a shop's suggestions). We expect most of the delay to come from the AI and speech services, and each tool call usually adds another trip to the AI.

## 6. Suggest one new product on every order call

**Decided:** 7 December 2026

On every call where he is ordering, we mention one product he has never bought. It comes last on the list (decision 4) and is mentioned by name only.

> **Review later:** if he says "bas" (that's all) before hearing the new product, we mention it once and then read back the order. This makes sure he hears it on every order call, but it could feel pushy. Check it in the shopkeeper trials.

**It must be relevant:**

1. He has never bought it, and it's in stock. Another size of something he already buys doesn't count as new.
2. It's in a category he already buys. For example, we wouldn't offer hair gel to a shop that only buys food.

**If several fit, choose in this order:** new launch, Marico's hint (`Cross_Sell_Opportunity`), preferred brand, then the category he spends most on. If there's still a tie, choose the cheapest pack, because it's the easiest to try.

**When to skip it:** he's busy, complaining or doesn't want to order.

**New launches:** Marico's data has no launch dates, so we keep a list in the settings file. It's empty until Marico tells us what is new.

**After he answers** (to be built in step 7, call memory):

| Stage | When | What the agent does |
|---|---|---|
| **New** | He has never bought it | Mentions it at "Aur kuch?" |
| **Trial** | He said yes once | On the next call, asks how it sold and offers it again |
| **Regular** | He has ordered it twice | Treats it like his other products, with a shelf estimate and quantity |

- The trial question takes the new product's place on the list, so the call doesn't get longer.
- If a trial product isn't selling, we don't push it again.
- If he refuses a new product, we offer a different one next time and don't repeat the refused one for the next 3 calls (our assumption, can be changed).
- We need the trial stage because one order doesn't tell us how fast a product sells in his shop. The second order does.

**Why not embeddings?** We considered matching products to shops with cosine similarity, and tested it by hiding one product each shop buys and checking whether similarity could find it. It scored 0.50 to 0.51, where 0.50 is a random guess. The purchases in this synthetic data look random, so there is no pattern to learn. Similarity also tends to pick other sizes of the same product. With only 20 products, the category rule is simpler and easy to explain. We tested simple word and category vectors, not an AI embedding model. Embeddings are worth trying again with a larger catalogue and real sales data.

## 7. Use a database to store each customer's history

**Decided:** 7 December 2026. **To be built later**, with steps 6 and 7.

We store each shop's history in a database, so the agent remembers what he bought, what we recommended, and what he accepted or refused.

| | Use for |
|---|---|
| **Excel** | Marico's starting data. We only read it and never change it |
| **SQLite** | Everything that changes during calls, in our prototype |
| **PostgreSQL** | The real product, where thousands of calls save at once |

**What we store**

| Table | What it holds |
|---|---|
| `shop_products` | One row for each product a shop has bought or been offered: its stage (trial, regular or refused), last orders, and how often it was offered and accepted. No row means it's new to him |
| `suggestions` | What we recommended on each call, why, and what he said |
| `orders` and `order_items` | What he ordered, how many and at what price |
| `calls` | When we called and how it ended |
| `follow_ups` | Callbacks, complaints and requests for a human |

Distributor stock and do-not-call requests also go into the database, because calls change them.

**How we keep it fast and safe**

1. Before the call, read that shop's rows once and keep them in memory.
2. During the call, save each answer as it happens, so nothing is lost if the call drops.
3. When he confirms, save the order, reduce the stock and update his history together, so they can't disagree.

**Why:** without it, the agent would forget everything after each call, and two shops could be sold the same stock. The brief allows Excel, CSV or lightweight databases, so this is our choice. SQLite is free, needs no server and comes with Python.
