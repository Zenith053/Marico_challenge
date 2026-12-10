# Marico AI Telecalling Agent

An AI sales agent that calls a kirana shop in the owner's language and suggests what he is about to run out of. It takes the order, checks every quantity against the distributor's stock, reads the order back for an explicit yes, and hands complaints, callbacks and requests for a person to the sales team.

Built for Marico's *AI-Powered General Trade Tele-calling* challenge. All shops, people and numbers are the synthetic data Marico supplied, and calls are simulated in the browser: nothing dials a real phone.

| Result | |
|---|---|
| Marico's 19 call scenarios, with the real AI | 19 passed |
| Surprise calls: English switch, boxes, complaint, out of stock, changed quantities, callbacks | 8 of 8 passed |
| Automated tests, no AI or keys needed | 502, on SQLite and on MySQL |
| Largest scale tested | 10 lakh made-up shops: a call starts in 0.6 s |
| Cost of a 3-minute call | about ₹3, of which the AI is ₹0.18 |

**Slides:**
- Solution presentation (architecture, technology stack, integrations): [Google Drive](https://drive.google.com/file/d/1q2zlAQfH6QSE-S2uLLHyENw09Uge-gzm/view?usp=sharing) · [in this repo](submission/Solution.pdf)
- Scalability approach (pilot to 5 lakh shops): [Google Drive](https://drive.google.com/file/d/1tILZQ5J44fKRbC3oMKfE4Rf1ocB-Ns_c/view?usp=sharing) · [in this repo](submission/Scalability.pdf)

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
| **The call** | In his language, with interruptions, silences and a switch to English handled. The AI talks; code keeps the facts |
| **Order** | Read back in full, and saved only after an explicit yes. A change needs a new yes. Two calls can never sell the same last units |
| **Hand-over** | Complaints, callbacks, a wish for a person, do-not-call requests and his mood are saved for the team. The next call remembers them |
| **History** | Every finished call with its bill, notes and conversation |

## Architecture

**One rule shapes the design: the AI only talks, and ordinary, tested code owns every fact.** Prices, totals and stock come only from tools, a quantity counts only if he said it, and nothing is saved without a clear yes. So a made-up total or a guessed quantity can't reach the order, whichever AI is used.

```mermaid
flowchart LR
  Page["Call page<br/>microphone, speaker, live order<br/>WebRTC echo cancellation"]
  subgraph Server["Call server · Python, FastAPI"]
    Voice["Voice link<br/>WebSocket"]
    Conv["Conversation<br/>one per call"]
    Checks["Order checks<br/>said it? unit? stock?<br/>fair share? a clear yes?"]
    Live["Live order"]
  end
  Speech["Sarvam speech<br/>saaras listens<br/>bulbul speaks"]
  LLM["AI · DeepSeek V4.1 Flash<br/>backup: Sarvam 105B"]
  Brain["Sales brain<br/>no AI, nightly"]
  DB[("Database<br/>MySQL, or SQLite<br/>for the demo")]
  Team["Sales team"]

  Page <-->|audio| Voice
  Voice <-->|"audio, words, sound"| Speech
  Voice --> Conv
  Conv <-->|"his words, reply"| LLM
  Conv -->|"tool calls"| Checks
  Checks --> Live
  Live -->|"order after a yes"| DB
  DB -->|follow-ups| Team
  DB -->|history| Brain
  Brain -->|"shop brief"| Conv

  classDef code fill:#0B6B43,stroke:#0B6B43,color:#fff
  classDef ai fill:#FDF0DC,stroke:#E8A33D,color:#7A4B00
  classDef ext fill:#EEF3EF,stroke:#A9C9B8,color:#0B3D2E
  classDef data fill:#0B3D2E,stroke:#0B3D2E,color:#fff
  class Voice,Conv,Checks,Live,Brain code
  class LLM ai
  class Page,Speech,Team ext
  class DB data
```

Green is our own code, with no AI; amber is the AI; grey is an outside service or person; dark is data.

| Part | Where | What it does |
|---|---|---|
| Call page | `agent/page.html` | Microphone with echo cancellation, speaker, live order, History tab |
| Voice link | `agent/web.py` | WebSocket to the page: audio in 100 ms pieces, words and sentences back |
| Conversation | `agent/conversation.py` | One per call. Adds notes when he interrupts, goes quiet or changes language, and catches ₹ amounts the AI made up before he hears them |
| Rules for the AI | `agent/instructions.py` | How to sell, when to stop, what never to promise |
| Order checks | `agent/tools.py` | Did he say this number? Box or piece? In stock? Within a fair share? A clear yes? |
| AI services | `agent/ai.py`, `agent/chat_completions.py`, `agent/gemini.py` | One interface for every AI. Retries, and a backup model after two empty answers |
| Speech | `agent/speech.py` | Sarvam or Azure, with a cache of spoken sentences |
| Sales brain | `sales_brain/` | Call list, shelf estimate, suggestions, fair shares, one new product, memory of past calls. No AI |
| Live order and database | `sales_brain/live_call.py`, `sales_brain/store.py` | The order during a call, stock reservations, saves on SQLite or MySQL |

### One turn of a call

A real exchange from a voice test, as Sarvam's listening service wrote it:

```mermaid
sequenceDiagram
  participant S as Shopkeeper
  participant A as AI (DeepSeek)
  participant C as Order checks
  participant O as Order and stock
  S->>A: "Set Wet Hair Gel के 4 डब्बे भेज दो"
  A->>C: set_item(4, box)
  C-->>A: refused, boxes aren't pieces, so ask
  A->>S: "एक डब्बे में कितने piece होते हैं?"
  S->>A: "12 आते हैं, तो 48 भेज दो"
  A->>C: set_item(48, piece)
  C->>O: he said 48, in stock, within his fair share
  A->>C: read_order
  C-->>A: 48 × ₹100 = ₹4,800, from the price list
  A->>S: "48 piece, कुल 4800 रुपये। लगा दूँ?"
  S->>A: "हाँ जी, place कर दो"
  A->>C: confirm_order(clear yes)
  C->>O: saved, stock locked while it saves
```

Also checked on every turn: a number he never said (it asks how many), an unusual quantity (it checks with him), out of stock (it says so and offers what is there), a change after the read-back (it needs a new yes), and a switch of language (the AI is told to reply in his language, and back again).

### Technology stack

| Layer | What we use | Why, from our own measurements |
|---|---|---|
| Voice in the browser | Chrome with WebRTC echo cancellation | Echo fell from 21 dB to about −4 dB, for 55–75 ms more delay |
| Listening | Sarvam saaras v4, streaming, code-mixed | Hindi with English product names kept in English letters |
| Conversation AI | DeepSeek V4.1 Flash on Sarvam; Sarvam 105B as backup | 0.4–0.8 s a reply and reliable tool use; 105B was faster but made up order lines. Gemini is one setting away |
| Speaking | Sarvam bulbul v3; Azure for Assamese | One voice across Indian languages; a repeated sentence is cached and costs nothing |
| Server | Python 3, FastAPI, WebSocket | One conversation per call; nothing kept between calls, so servers can be added |
| Sales brain | Plain Python rules | Matched the ML models we tried: 1.8 against 1.9 pieces off on new cases |
| Data | MySQL with row locks; SQLite for the demo | 100 calls at once: 0 failed saves, against 26–88% on SQLite |

The reasons behind each choice are in [Design Decisions.md](Design%20Decisions.md).

## Scale: what we asked, and what we found

We grew Marico's 100 shops into made-up copies, ten times at a time up to 10 lakh, with a month of calls in the database, and fixed what broke at each step:

| Shops | What broke first | Before | After the fix |
|---|---|---|---|
| 1 thousand | 100 calls at once: SQLite locks the whole file | 26% of saves failed | 0 failed, on MySQL |
| 10 thousand | Each call re-read every shop's history | 2.9 s to start a call | 0.15 s |
| 1 lakh | Call start; the workbook is full | 175 s | 0.34 s |
| 5 lakh | Call start; today's list took 3.5 min | over 10 min | 0.30 s |
| 10 lakh | Every shop's history in one process | out of memory | 0.6 s |

**Can two calls sell the same last units?** No. An order locks its distributor's stock rows in a fixed order while it saves, and a save that MySQL stops is run again.

**Can several call servers share the work?** Yes. Servers keep nothing between calls, and the database records which shop is on a call, so two servers never call the same shop.

**How is the work split at 5 lakh shops?** By distributor: about 1,000 of them with 500 shops each, the size of the pilot. A call reads only its distributor's shops, and the nightly call list runs distributors side by side (about 1.3 min for 10 lakh shops on 12 processes, worked out). Each region can have its own database.

**How big is the load?** Calling every shop once every 14 days is about 36,000 calls a day, about 225 at once. MySQL on one laptop saved 360–390 times a second, and a call saves only a few times.

**What runs out first, tokens or requests?** Requests a minute. A call makes about 10 AI requests of about 7,000 tokens, and Sarvam reuses 86% of each (checked with a paid call). At 5 lakh shops that is about 740 AI and 1,000 speaking requests a minute: our current plan holds about 15 calls at once, Sarvam's Business plan 609.

**What does a call cost?** About ₹3 for 3 minutes: the AI ₹0.18, speech the rest.

**What if the AI sends an empty answer?** It is asked again at once, and Sarvam 105B answers the turn after two empty replies.

**Geographies and languages?** The data has 10 languages in 15 states, plus English. The language is a setting per shop: Sarvam speaks 9 of them and Azure speaks Assamese. Each shop is called in its own calling window, so calls spread across the day.

**How do we get from a pilot to 5 lakh?** Four 10x steps: 1 distributor, then 10, 100 and 1,000. We move up only when no wrong or unconfirmed order is saved, complaints are no higher than with salesmen, and orders per call hold up.

**What comes next?** Two fixes worked out from the code: AI requests on their own threads, so a slow AI never holds up a server's audio; and random waits with a time limit when the AI is busy, so calls don't all retry at once. The full method, numbers and open items are in [Where it breaks.md](Where%20it%20breaks.md).

## Checks

```bash
.venv/bin/python -m pytest                                  # every test, on SQLite, no keys needed
experiments/mysql_local.sh && MARICO_TEST_MYSQL=1 .venv/bin/python -m pytest   # the same on MySQL
.venv/bin/python -m experiments.scenarios deepseek          # Marico's 19 scenarios with the real AI (paid)
.venv/bin/python -m experiments.scenarios deepseek SURPRISE # the 8 surprise calls (paid)
.venv/bin/python -m experiments.scale_after 100000 mysql    # the scale test, no AI or speech
```

Each scenario has its own pass criteria in `experiments/scenarios.py`.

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
| `experiments/` | Scenario runner, scale tests, the script for a person to play the shopkeeper, MySQL helper |
| `tests/` | Automated tests |
| `submission/` | The solution and scalability slides, as PowerPoint and PDF |
| `Fw__IIIT_Hyderabad___Case_Study/` | Marico's brief and synthetic data, and our earlier build notes |
