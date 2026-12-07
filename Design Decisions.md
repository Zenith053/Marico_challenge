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
