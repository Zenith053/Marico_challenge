"""Two separate logs, so that live calls are never buried in development detail.

- logs/build.log: loading, checks and calculations. Plain text, for us while building.
- logs/live.log: what happens on calls. One JSON object per line, so it can be searched.

A program calls `start()` once when it begins, or `start(live_mode=True)` when it takes calls.
In live mode, the build log keeps only warnings and errors. Build messages never go to
live.log in either mode. Without `start()`, nothing is written.
"""

import json
import logging
import sys
from datetime import datetime
from logging.handlers import RotatingFileHandler, TimedRotatingFileHandler

from sales_brain import settings

build = logging.getLogger("marico.build")
live = logging.getLogger("marico.live")
for _logger in (build, live):
    _logger.propagate = False  # keeps each log out of the other, and out of other tools' logs
    _logger.addHandler(logging.NullHandler())


class _JsonLine(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line = {
            "time": datetime.fromtimestamp(record.created).astimezone().isoformat("T", "milliseconds"),
            "level": record.levelname,
            "call_id": getattr(record, "call_id", None),
            "event": record.getMessage(),
            "details": getattr(record, "details", {}),
        }
        if record.exc_info and record.exc_info[0]:
            line["error"] = self.formatException(record.exc_info)
        return json.dumps(line, ensure_ascii=False, default=str)


def start(live_mode: bool = False) -> None:
    """Open the log files. Safe to call again, for example to change mode."""
    stop()
    settings.LOG_DIR.mkdir(parents=True, exist_ok=True)

    build_file = RotatingFileHandler(
        settings.LOG_DIR / "build.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
    )
    build_file.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
    build.addHandler(build_file)
    build.setLevel(logging.WARNING if live_mode else logging.DEBUG)

    if live_mode:
        # A new file each day, kept for 30 days. Opened only in live mode.
        live_file = TimedRotatingFileHandler(
            settings.LOG_DIR / "live.log", when="midnight", backupCount=30, encoding="utf-8"
        )
        live_file.setFormatter(_JsonLine())
        live.addHandler(live_file)
        live.setLevel(logging.INFO)

    active = live if live_mode else build

    def log_crash(kind, error, trace):
        if not issubclass(kind, KeyboardInterrupt):
            active.critical("Program crashed", exc_info=(kind, error, trace))
        sys.__excepthook__(kind, error, trace)

    sys.excepthook = log_crash


def stop() -> None:
    """Close the log files."""
    for logger in (build, live):
        for handler in list(logger.handlers):
            if not isinstance(handler, logging.NullHandler):
                logger.removeHandler(handler)
                handler.close()
    sys.excepthook = sys.__excepthook__


def call_event(call_id: str, event: str, /, **details) -> None:
    """Record something that happened on a live call, such as an item being added."""
    live.info("%s", event, extra={"call_id": call_id, "details": details})


def call_problem(call_id: str, event: str, /, **details) -> None:
    """Record something that went wrong on a live call, with the error if there is one."""
    live.error("%s", event, exc_info=True, extra={"call_id": call_id, "details": details})
