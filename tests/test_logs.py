import json
import sys

from sales_brain import logs
from sales_brain.data import load
from sales_brain.shelf import main, shelf


def read_live(folder):
    return [json.loads(line) for line in (folder / "live.log").read_text("utf-8").splitlines()]


def test_build_work_goes_to_the_build_log_only(temporary_logs):
    main(["R003"])
    text = (temporary_logs / "build.log").read_text("utf-8")
    assert "Loaded and checked the workbook" in text
    assert "R003 P017: 1.0 left, runs out 2026-11-22, not sure" in text
    assert not (temporary_logs / "live.log").exists()


def test_live_log_has_only_call_events(temporary_logs):
    logs.start(live_mode=True)
    shelf(load(), "R003")
    logs.call_event("C1", "item added", sku="P001", units=5)

    (line,) = read_live(temporary_logs)
    assert (line["call_id"], line["event"], line["level"]) == ("C1", "item added", "INFO")
    assert line["details"] == {"sku": "P001", "units": 5}


def test_live_mode_keeps_only_warnings_in_the_build_log(temporary_logs):
    logs.start(live_mode=True)
    shelf(load(), "R003")
    lines = (temporary_logs / "build.log").read_text("utf-8").splitlines()
    assert lines and all(" WARNING " in line for line in lines)


def test_live_log_keeps_hindi_readable_and_one_event_per_line(temporary_logs):
    logs.start(live_mode=True)
    logs.call_event("C1", "shopkeeper said", text="पाँच भेज दो\nजल्दी, 100%")
    assert "पाँच भेज दो" in (temporary_logs / "live.log").read_text("utf-8")
    (line,) = read_live(temporary_logs)
    assert line["details"]["text"] == "पाँच भेज दो\nजल्दी, 100%"


def test_live_problems_include_the_error(temporary_logs):
    logs.start(live_mode=True)
    try:
        raise RuntimeError("speech service is down")
    except RuntimeError:
        logs.call_problem("C1", "could not hear the shopkeeper")
    logs.call_problem("C1", "no reply")

    with_error, without_error = read_live(temporary_logs)
    assert with_error["level"] == "ERROR"
    assert "speech service is down" in with_error["error"]
    assert "error" not in without_error


def test_crashes_are_logged_in_the_active_log(temporary_logs, capsys):
    error = RuntimeError("boom")
    logs.start()
    sys.excepthook(RuntimeError, error, None)
    assert "boom" in (temporary_logs / "build.log").read_text("utf-8")

    logs.start(live_mode=True)
    sys.excepthook(RuntimeError, error, None)
    (line,) = read_live(temporary_logs)
    assert line["level"] == "CRITICAL" and "boom" in line["error"]


def test_starting_twice_does_not_write_twice(temporary_logs):
    logs.start(live_mode=True)
    logs.start(live_mode=True)
    logs.call_event("C1", "call started")
    assert len(read_live(temporary_logs)) == 1


def test_nothing_is_written_without_start(temporary_logs):
    logs.build.warning("ignored")
    logs.call_event("C1", "ignored")
    assert not temporary_logs.exists()
