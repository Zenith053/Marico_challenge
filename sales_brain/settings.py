"""Settings for the sales brain. Change values here, not in the code."""

import os
from datetime import date
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
DATA_FILE = PROJECT_DIR / "Fw__IIIT_Hyderabad___Case_Study" / "Marico_Synthetic_Data.xlsx"


# The workbook is from this date, so all calculations treat it as today. To see how things look
# on a later day, run a command with MARICO_TODAY=2026-11-25 in front of it.
SNAPSHOT_DATE = date(2026, 11, 20)
TODAY = date.fromisoformat(os.environ.get("MARICO_TODAY") or SNAPSHOT_DATE.isoformat())

# Days between placing an order and the goods arriving. Our assumption.
DELIVERY_DAYS = 2

# Real sales could be this much slower or faster than the monthly average. Our assumption.
SALES_MARGIN = 0.20

# build.log and live.log go here. See logs.py.
LOG_DIR = PROJECT_DIR / "logs"

# Sentences that a paid speech service has already spoken, to use again for free.
SPEECH_DIR = PROJECT_DIR / "speech"

# The most product names the agent says at once. The list itself can be longer.
NAMES_AT_ONCE = 3

# A call brings up at most this many products, so that it stays short: the first ones one at a
# time with a number, then the next ones by name in one question, then the new product. The rest
# come up on the next call. Testing showed 6 to 10 products made calls long and tiring.
SUGGEST_FIRST = 2
MENTION_NEXT = 3

# How long the distributor's current stock must last, as we share it between shops. Marico's
# data has no restocking dates, so this is our assumption.
STOCK_MUST_LAST_DAYS = 14

# A shop's fair share is at least this many days of its own sales, if there is enough stock.
MIN_SHARE_DAYS = 7

# Suggest this much extra of a low product, unless it would take the shop past the maximum
# days of stock or past its fair share. Our assumptions.
EXTRA_WHEN_LOW = 0.25
MAX_DAYS_OF_STOCK = 45

# If he asks for more than this many times his usual quantity, check that we heard it right.
UNUSUAL_TIMES = 3

# How many of a product to suggest to a shop that has never bought it, if he asks us and no shop of
# his size sells it yet, such as a new launch. Our assumption.
TRIAL_UNITS = 3

# A first order of one product is never worth more than this much of his typical order, unless one
# piece already is. It only stops extreme cases: in Marico's data, about 9 in 10 orders of a single
# product are worth less than this or close to it.
FIRST_ORDER_VALUE = 0.5

# Call a shop when its low products are worth this much of its typical order. A lower number
# means calling earlier, with fewer empty shelves but more deliveries.
WORTH_A_CALL = 0.25

# After an order, leave the shop alone for this much of its usual gap between orders.
REST_AFTER_ORDER = 0.25

# A shop is overdue when it is this far past its usual gap between orders. Our assumption.
OVERDUE_BUFFER = 0.20

# If he answers but doesn't order, wait this many days before calling again. If he gave no clear
# message and must be out of stock, we try once more the next day.
DAYS_AFTER_NO_ORDER = 3

# Don't offer a new product again for this many calls after he didn't take it.
CALLS_AFTER_REFUSAL = 3

# How long we remember what he said and what he couldn't get.
REMEMBER_DAYS = 60

# If he couldn't get a product he wanted, put him a little ahead of other shops once it is back:
# in the call list, and in sharing that product. A little more if he was upset. Our assumptions.
EXTRA_FOR_MISSED = 0.10
EXTRA_IF_UPSET = 0.10

# If he says we call too often, we take a step: wait longer between calls, and suggest a little more
# each time so that he doesn't run out. Each time he says it adds a step. After some orders without
# a complaint about it, we go one step back. Our assumptions, to be adjusted as we learn.
MOST_STEPS = 3
WAIT_PER_STEP = 0.25  # of his usual gap between orders, on top of REST_AFTER_ORDER
UNITS_PER_STEP = 0.10  # on top of EXTRA_WHEN_LOW, with the same limits
ORDERS_TO_STEP_BACK = 2

# The most calls in one day, for the 97 shops we can call.
CALLS_PER_DAY = 20

# SKUs that have just been launched, such as ("P012",). They are suggested first, but only to
# shops they suit. Marico's data has no launch dates, so this stays empty until we are told.
NEW_LAUNCHES: tuple[str, ...] = ()


def secret(name: str) -> str:
    """A key from the environment, or from the .env file in the project folder. Empty if not set."""
    value, env_file = os.environ.get(name, ""), PROJECT_DIR / ".env"
    if not value and env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            key, _, text = line.partition("=")
            if key.strip() == name:
                value = text.strip().strip("\"'")
    return value


# Everything that happened after the workbook was made: calls, orders, stock and notes. A SQLite
# file, unless MARICO_DATABASE in .env gives a MySQL one (mysql://user:password@host:port/name).
DATABASE: Path | str = secret("MARICO_DATABASE") or PROJECT_DIR / "marico.db"
