import pytest

from sales_brain import logs, settings


@pytest.fixture(autouse=True)
def temporary_logs(tmp_path, monkeypatch):
    """Keep test runs out of the real log files and database."""
    monkeypatch.setattr(settings, "DATABASE", tmp_path / "test.db")
    monkeypatch.setattr(settings, "LOG_DIR", tmp_path / "logs")
    yield settings.LOG_DIR
    logs.stop()
