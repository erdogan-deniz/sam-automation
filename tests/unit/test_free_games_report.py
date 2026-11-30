"""Тесты честного отчёта app/free_games/report.py."""

from __future__ import annotations

from types import SimpleNamespace

import app.free_games.report as report_mod


def _cfg() -> SimpleNamespace:
    return SimpleNamespace()


def _capture(monkeypatch) -> dict:
    calls: dict = {}
    monkeypatch.setattr(
        report_mod, "toast", lambda t, m: calls.setdefault("toast", (t, m))
    )
    monkeypatch.setattr(
        report_mod,
        "send_telegram",
        lambda text, cfg: calls.setdefault("tg", text),
    )
    return calls


def test_report_ok_status_marks_success(monkeypatch):
    calls = _capture(monkeypatch)
    report_mod.report_result(
        status="ok", added=5, refused=0, error=0, hit_cap=False, cfg=_cfg()
    )
    assert "готово" in calls["toast"][1]
    assert "✅" in calls["tg"]


def test_report_dry_run_says_to_add_not_added(monkeypatch):
    calls = _capture(monkeypatch)
    report_mod.report_result(
        status="dry_run",
        added=194,
        refused=0,
        error=0,
        hit_cap=False,
        cfg=_cfg(),
    )
    assert "к добавлению 194" in calls["toast"][1]
    assert "Free content" in calls["toast"][0]


def test_report_hit_cap_never_says_all_added(monkeypatch):
    calls = _capture(monkeypatch)
    report_mod.report_result(
        status="ok",
        added=1200,
        refused=0,
        error=0,
        hit_cap=True,
        cfg=_cfg(),
    )
    assert "стена" in calls["toast"][1]
    assert "⚠️" in calls["tg"]  # НЕ ✅ — упор в лимит не чистый успех


def test_report_session_dead_never_marks_success(monkeypatch):
    # Слепая зона аудита 2026-08-10: мёртвая CM-сессия посреди прогона
    # (add_licenses абортит вместо бесконечного ретрая) — отчёт обязан честно
    # отличать это от чистого "готово", а не молча показывать ✅.
    calls = _capture(monkeypatch)
    report_mod.report_result(
        status="ok",
        added=5,
        refused=0,
        error=0,
        hit_cap=False,
        session_dead=True,
        cfg=_cfg(),
    )
    assert "сессия" in calls["toast"][1].lower()
    assert "⚠️" in calls["tg"]  # НЕ ✅


def test_report_interrupted_never_marks_success(monkeypatch):
    calls = _capture(monkeypatch)
    report_mod.report_result(
        status="interrupted",
        added=3,
        refused=0,
        error=0,
        hit_cap=False,
        cfg=_cfg(),
    )
    assert "прервано" in calls["toast"][1]
    assert "⚠️" in calls["tg"]


def test_report_error_status_marks_qualified(monkeypatch):
    calls = _capture(monkeypatch)
    report_mod.report_result(
        status="error", added=1, refused=0, error=0, hit_cap=False, cfg=_cfg()
    )
    assert "прервано ошибкой" in calls["toast"][1]
    assert "⚠️" in calls["tg"]


def test_report_refused_or_error_marks_qualified(monkeypatch):
    calls = _capture(monkeypatch)
    report_mod.report_result(
        status="ok", added=5, refused=2, error=0, hit_cap=False, cfg=_cfg()
    )
    assert "оговорками" in calls["toast"][1]
    assert "⚠️" in calls["tg"]


def test_report_dry_run_marks_success_without_adding(monkeypatch):
    calls = _capture(monkeypatch)
    report_mod.report_result(
        status="dry_run",
        added=0,
        refused=0,
        error=0,
        hit_cap=False,
        cfg=_cfg(),
    )
    assert "dry-run" in calls["toast"][1]
    assert "✅" in calls["tg"]


def test_stalled_run_is_not_ok(monkeypatch):
    calls = _capture(monkeypatch)
    report_mod.report_result(
        status="ok",
        added=3,
        refused=0,
        error=0,
        hit_cap=False,
        stalled=True,
        cfg=_cfg(),
    )
    assert "Steam не отвечает" in calls["toast"][1]
    assert calls["tg"].startswith("⚠️")


def test_deferred_are_shown_and_not_ok(monkeypatch):
    calls = _capture(monkeypatch)
    report_mod.report_result(
        status="ok",
        added=1,
        refused=0,
        error=0,
        hit_cap=False,
        deferred=19,
        cfg=_cfg(),
    )
    assert "отложено 19" in calls["toast"][1]
    assert calls["tg"].startswith("⚠️")


def test_no_grant_stop_is_not_ok(monkeypatch):
    calls = _capture(monkeypatch)
    report_mod.report_result(
        status="ok",
        added=0,
        refused=0,
        error=0,
        hit_cap=False,
        no_grant=True,
        cfg=_cfg(),
    )
    assert "Steam перестал выдавать" in calls["toast"][1]
    assert calls["tg"].startswith("⚠️")


def test_rate_limit_stop_is_not_ok(monkeypatch):
    calls = _capture(monkeypatch)
    report_mod.report_result(
        status="ok",
        added=13,
        refused=0,
        error=0,
        hit_cap=False,
        rate_limited=True,
        cfg=_cfg(),
    )
    assert "Steam просит реже" in calls["toast"][1]
    assert calls["tg"].startswith("⚠️")
