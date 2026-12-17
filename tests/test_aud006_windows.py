"""AUD-006 cross-platform / Windows compatibility regression tests."""

from __future__ import annotations

from zoneinfo import ZoneInfo

from backend.services import case_documents, hako_worker


def test_aud006_extract_subprocess_works_cross_platform() -> None:
    res = case_documents.extract("txt", b"Deliver a working README.\nSecond line.")
    assert res.status == "ready"
    assert "Deliver a working README." in res.text
    assert len(res.segments) == 1


def test_aud006_iana_timezone_loads_on_windows() -> None:
    zone_name = "Asia/Yekaterinburg"
    tz = ZoneInfo(zone_name)
    assert tz.key == zone_name


def test_aud006_hako_worker_module_imports_cleanly() -> None:
    assert callable(hako_worker.Worker)
