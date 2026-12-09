# Marico AI Telecalling Agent

An AI sales agent that calls a kirana shop in the owner's language and suggests what he is about to run out of. It takes the order, checks every quantity against the distributor's stock, reads the order back for an explicit yes, and hands complaints, callbacks and requests for a person to the sales team.

Built for Marico's *AI-Powered General Trade Tele-calling* challenge. All shops, people and numbers are the synthetic data Marico supplied, and calls are simulated in the browser: nothing dials a real phone.

## Try it in two minutes

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m agent.web          # then open http://127.0.0.1:8000
```

This uses the **practice AI**: it follows fixed rules, needs no keys and sends nothing anywhere. Choose a shop, press **Call** and type as the shopkeeper, for example `Parachute 500 ml 10 aur Saffola Honey 4`, then `bas` and `haan`. The **History** tab then shows the call, its bill and what was said.

With the real AI and Indian-language voice (paid Sarvam credit):

```bash
echo "SARVAM_API_KEY=your-key" >> .env
.venv/bin/python -m agent.web --ai deepseek --speech sarvam
```

Tick **Talk instead of typing** to speak to it.

## What it does

| Part | What happens |
|---|---|
| **Who to call** | Each morning: shops that are running low or overdue, callbacks they asked for, and products that are back in stock. Do-not-call shops never appear. Ordered by sales at risk, in each shop's preferred calling window |
| **What to suggest** | His shelf is estimated from his order history, so he hears what will run out before his next order. Quantities are capped at a fair share of the distributor's stock, and at most one new product is offered, with a trial quantity based on what similar shops sell |
| **The call** | The AI talks; code keeps the facts. Every price, total and stock figure comes from tools, and a quantity is accepted only if he actually said it. Amounts the AI makes up are caught before he hears them |
| **Order** | Read back in full, and saved only after an explicit yes. A change needs a new yes. Two calls can never sell the same last units |
| **Hand-over** | Complaints, callbacks, a wish for a person, do-not-call requests and his mood are saved for the team. The next call remembers them |
| **History** | Every finished call with its bill, notes and conversation |

## How it is built

```
Call page (browser: microphone, speaker with echo cancellation)
   │  WebSocket
   ▼
agent/web.py ── speech: Sarvam saaras (listen) + bulbul (speak), or Chrome
   │
agent/conversation.py ── the AI (DeepSeek via Sarvam; Gemini or Sarvam 105B by one setting)
   │  tool calls
agent/tools.py ── checks every quantity, unit and yes before it reaches the order
   │
sales_brain/ ── call list, shelf estimate, suggestions, fair shares, live order, memory
   │
sales_brain/store.py ── SQLite (demo) or MySQL (many calls at once), row locks on stock
```

The reasons behind each choice are in [Design Decisions.md](Design%20Decisions.md). How far it scales, where it broke and what we fixed are in [Where it breaks.md](Where%20it%20breaks.md).

## Checks

```bash
.venv/bin/python -m pytest                                  # every test, on SQLite, no keys needed
experiments/mysql_local.sh && MARICO_TEST_MYSQL=1 .venv/bin/python -m pytest   # the same on MySQL
.venv/bin/python -m experiments.scenarios deepseek          # Marico's 19 scenarios with the real AI (paid)
```

Marico's 19 call scenarios all passed with DeepSeek in our last full run. Each has its own pass criteria in `experiments/scenarios.py`.

## Using MySQL

SQLite is the default, so nothing needs installing. For many calls at once:

```bash
experiments/mysql_local.sh                       # starts MySQL under your user and writes MARICO_DATABASE to .env
.venv/bin/python -m sales_brain.store copy marico.db   # move earlier calls across, if any
.venv/bin/python -m sales_brain.master import          # shop data into the database, for more shops than a workbook holds
```

## Folders

| Folder | What is in it |
|---|---|
| `agent/` | The conversation, its tools, the AI and speech services, and the call page |
| `sales_brain/` | Everything that doesn't need an AI: data loading and checks, call list, suggestions, stock, the database |
| `experiments/` | Scenario runner, the script for a person to play the shopkeeper, MySQL helper |
| `tests/` | Automated tests |
| `submission/` | The solution and scalability slides, as PowerPoint and PDF |
| `Fw__IIIT_Hyderabad___Case_Study/` | Marico's brief and synthetic data, and our earlier build notes |
