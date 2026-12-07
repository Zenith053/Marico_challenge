import pytest

from sales_brain import logs, settings


@pytest.fixture(autouse=True)
def temporary_logs(tmp_path, monkeypatch):
    """Keep test runs out of the real log files."""
    monkeypatch.setattr(settings, "LOG_DIR", tmp_path / "logs")
    yield settings.LOG_DIR
    logs.stop()
