"""Settings for the sales brain. Change values here, not in the code."""

from datetime import date
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
DATA_FILE = PROJECT_DIR / "Fw__IIIT_Hyderabad___Case_Study" / "Marico_Synthetic_Data.xlsx"

# The stock snapshot is from this date, so all calculations treat it as today.
TODAY = date(2026, 11, 20)

# Days between placing an order and the goods arriving. Our assumption.
DELIVERY_DAYS = 2

# Real sales could be this much slower or faster than the monthly average. Our assumption.
SALES_MARGIN = 0.20

# build.log and live.log go here. See logs.py.
LOG_DIR = PROJECT_DIR / "logs"

# Products the agent suggests with a quantity, then names only when asking "anything else?".
# One of those names is a new product, if there is a suitable one.
MAX_LEAD_PRODUCTS = 3
MAX_REMINDERS = 3

# SKUs that have just been launched, such as ("P012",). They are suggested first, but only to
# shops they suit. Marico's data has no launch dates, so this stays empty until we are told.
NEW_LAUNCHES: tuple[str, ...] = ()
