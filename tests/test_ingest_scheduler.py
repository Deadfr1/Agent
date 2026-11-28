import logging
import sys
from types import SimpleNamespace

import pytest

from app.config import get_settings
from app.ingest import __main__ as ingest_cli


def test_catalog_scheduler_refreshes_immediately_and_repeats_at_interval():
    from app.ingest.scheduler import run_catalog_scheduler

    class StopScheduler(Exception):
        pass

    events = []

    def run_once():
        events.append("run")
        return True

    def wait(seconds):
        events.append(("wait", seconds))
        if events.count("run") == 2:
            raise StopScheduler

    with pytest.raises(StopScheduler):
        run_catalog_scheduler(6, run_once=run_once, wait=wait)

    assert events == ["run", ("wait", 6 * 60 * 60), "run", ("wait", 6 * 60 * 60)]


def test_catalog_scheduler_continues_after_failed_import(caplog):
    from app.ingest.scheduler import run_catalog_scheduler

    caplog.set_level(logging.INFO)

    class StopScheduler(Exception):
        pass

    attempts = iter([False, True])
    refresh_count = 0

    def run_once():
        nonlocal refresh_count
        refresh_count += 1
        return next(attempts)

    def wait(_seconds):
        if refresh_count == 2:
            raise StopScheduler

    with pytest.raises(StopScheduler):
        run_catalog_scheduler(1, run_once=run_once, wait=wait)

    assert refresh_count == 2
    assert "Catalog refresh failed" in caplog.text
    assert "Catalog refresh completed" in caplog.text


@pytest.mark.parametrize("interval", [0, -1])
def test_catalog_scheduler_rejects_non_positive_interval(interval):
    from app.ingest.scheduler import run_catalog_scheduler

    with pytest.raises(ValueError, match="positive"):
        run_catalog_scheduler(
            interval,
            run_once=lambda: pytest.fail("invalid schedule ran an import"),
            wait=lambda _seconds: pytest.fail("invalid schedule waited"),
        )


def test_catalog_refresh_interval_defaults_to_six_hours(monkeypatch):
    monkeypatch.delenv("CATALOG_REFRESH_INTERVAL_HOURS", raising=False)

    assert get_settings().catalog_refresh_interval_hours == 6


def test_catalog_refresh_interval_reads_environment(monkeypatch):
    monkeypatch.setenv("CATALOG_REFRESH_INTERVAL_HOURS", "2.5")

    assert get_settings().catalog_refresh_interval_hours == 2.5


def test_schedule_cli_runs_catalog_only_refresh(monkeypatch):
    intervals = []
    refresh_sources = []

    monkeypatch.setattr(
        ingest_cli,
        "get_settings",
        lambda: SimpleNamespace(catalog_refresh_interval_hours=6),
    )
    monkeypatch.setattr(
        ingest_cli.Base.metadata,
        "create_all",
        lambda bind: None,
    )
    monkeypatch.setattr(
        ingest_cli,
        "_run_import",
        lambda source, operation: refresh_sources.append(source) or True,
    )
    monkeypatch.setattr(
        ingest_cli,
        "run_catalog_scheduler",
        lambda interval_hours, *, run_once, wait: (
            intervals.append(interval_hours),
            run_once(),
        ),
        raising=False,
    )
    monkeypatch.setattr(
        ingest_cli,
        "import_examples",
        lambda *args: pytest.fail("schedule must not import dialogue examples"),
    )
    monkeypatch.setattr(sys, "argv", ["ingest", "schedule"])

    ingest_cli.main()

    assert intervals == [6]
    assert refresh_sources == ["catalog"]
