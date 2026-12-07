"""Settings for the sales brain. Change values here, not in the code."""

from datetime import date
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
DATA_FILE = PROJECT_DIR / "Fw__IIIT_Hyderabad___Case_Study" / "Marico_Synthetic_Data.xlsx"

# The stock snapshot is from this date, so all calculations treat it as today.
TODAY = date(2026, 11, 20)
