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
| **Fine** | Not low even if sales were faster | Doesn't bring it up as a refill |

If the shopkeeper tells us how much is left, that replaces our estimate.

**Why:** we can't see the shelf. The labels let the agent sound confident only when the data supports it.

**Starting values (our assumptions, can be changed)**

- Slower/faster sales: 20%
- Delivery time: 2 days, as in decision 1
