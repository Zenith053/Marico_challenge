import os

import pytest

from sales_brain import logs, settings
from sales_brain.database import wipe
from sales_brain.store import TABLE_ORDER

# MARICO_TEST_MYSQL=1 runs every test on the MySQL database marico_test (experiments/mysql_local.sh),
# emptied before each test. Otherwise each test has its own SQLite file.
MYSQL = os.environ.get("MARICO_TEST_MYSQL") and str(settings.DATABASE).rsplit("/", 1)[0] + "/marico_test"


@pytest.fixture(autouse=True)
def temporary_logs(tmp_path, monkeypatch):
    """Keep test runs out of the real log files and database."""
    if MYSQL:
        wipe(MYSQL, TABLE_ORDER)
    monkeypatch.setattr(settings, "DATABASE", MYSQL or tmp_path / "test.db")
    monkeypatch.setattr(settings, "LOG_DIR", tmp_path / "logs")
    yield settings.LOG_DIR
    logs.stop()
