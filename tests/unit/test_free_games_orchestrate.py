"""Тесты оркестрации discover/add (app/free_games/orchestrate.py)."""

from __future__ import annotations

import contextlib
from pathlib import Path
from types import SimpleNamespace

import pytest

import app.free_games.orchestrate as orch
import app.free_games.state as state_mod


def _patch_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        state_mod, "CANDIDATES_FILE", tmp_path / "candidates.txt"
    )
    monkeypatch.setattr(state_mod, "ADDED_FILE", tmp_path / "added.txt")
    monkeypatch.setattr(state_mod, "REFUSED_FILE", tmp_path / "refused.txt")
    monkeypatch.setattr(state_mod, "ERROR_FILE", tmp_path / "error.txt")
    # Библиотека по умолчанию: папка Steam есть, в ней одно постороннее приложение.
    monkeypatch.setattr(orch, "find_steam_path", lambda: "C:/steam")
    monkeypatch.setattr(
        orch, "expand_packages_to_apps", lambda _p, _k: [999999]
    )


class _FakeClient:
    def __init__(self, licenses: dict) -> None:
        self.licenses = licenses


def _fake_cm_session(client):
    @contextlib.contextmanager
    def _cm(*_a, **_k):
        yield client

    return _cm


# ── discover(): owned/added/refused вычитание ───────────────────────────────


def test_discover_subtracts_owned_added_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_state(monkeypatch, tmp_path)
    monkeypatch.setattr(
        orch.discovery, "discover_candidates", lambda **_k: [1, 2, 3, 4, 5]
    )
    monkeypatch.setattr(orch, "find_steam_path", lambda: "C:/steam")
    monkeypatch.setattr(
        orch, "cm_session", _fake_cm_session(_FakeClient({999: object()}))
    )
    monkeypatch.setattr(orch, "expand_packages_to_apps", lambda _p, _pk: [2])

    state_mod.mark_added(3)
    state_mod.mark_refused(4)

    result = orch.discover()

    assert result == [1, 5]  # 2=owned, 3=added, 4=refused исключены
    assert state_mod.load_candidates() == [1, 5]


def test_discover_no_steam_path_skips_owned_subtraction(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _patch_state(monkeypatch, tmp_path)
    monkeypatch.setattr(
        orch.discovery, "discover_candidates", lambda **_k: [1, 2]
    )
    monkeypatch.setattr(orch, "find_steam_path", lambda: "")

    result = orch.discover()

    assert result == [1, 2]  # ничего не вычтено — Steam не найден


def test_discover_cm_login_failed_skips_owned_subtraction(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_state(monkeypatch, tmp_path)
    monkeypatch.setattr(
        orch.discovery, "discover_candidates", lambda **_k: [1, 2]
    )
    monkeypatch.setattr(orch, "find_steam_path", lambda: "C:/steam")
    monkeypatch.setattr(orch, "cm_session", _fake_cm_session(None))

    result = orch.discover()

    assert result == [1, 2]  # логин не удался — owned не вычтен, не падаем


def test_discover_passes_owned_and_exclude_to_catalog_search(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_state(monkeypatch, tmp_path)
    seen: dict = {}

    def fake_discover(**kw):
        seen.update(kw)
        return [1, 5]

    monkeypatch.setattr(orch.discovery, "discover_candidates", fake_discover)
    monkeypatch.setattr(orch, "find_steam_path", lambda: "C:/steam")
    monkeypatch.setattr(
        orch, "cm_session", _fake_cm_session(_FakeClient({999: object()}))
    )
    monkeypatch.setattr(orch, "expand_packages_to_apps", lambda _p, _pk: [2])
    monkeypatch.setattr(
        orch, "fetch_owned_games", lambda key, sid: [{"appid": 7}]
    )
    state_mod.mark_added(3)
    state_mod.mark_refused(4)

    result = orch.discover(
        api_key="k", steam_id="7656", types=frozenset({"dlc"})
    )

    assert result == [1, 5]
    assert seen["api_key"] == "k"
    assert seen["types"] == frozenset({"dlc"})
    # owned — из лицензий (2) и GetOwnedGames (7): к ним DLC берётся
    assert seen["owned"] == {2, 7}
    assert seen["exclude"] == {2, 7, 3, 4}


def test_discover_owned_games_failure_keeps_license_owned(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_state(monkeypatch, tmp_path)
    seen: dict = {}

    def fake_discover(**kw):
        seen.update(kw)
        return []

    def boom(key, sid):
        raise RuntimeError("GetOwnedGames: сбой")

    monkeypatch.setattr(orch.discovery, "discover_candidates", fake_discover)
    monkeypatch.setattr(orch, "find_steam_path", lambda: "C:/steam")
    monkeypatch.setattr(
        orch, "cm_session", _fake_cm_session(_FakeClient({999: object()}))
    )
    monkeypatch.setattr(orch, "expand_packages_to_apps", lambda _p, _pk: [2])
    monkeypatch.setattr(orch, "fetch_owned_games", boom)

    orch.discover(api_key="k", steam_id="7656")

    assert seen["owned"] == {2}


def test_run_passes_key_steam_id_and_types_to_discover(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_state(monkeypatch, tmp_path)
    seen: dict = {}
    monkeypatch.setattr(orch, "discover", lambda **kw: seen.update(kw) or [])
    monkeypatch.setattr(orch.report, "report_result", lambda **kw: None)

    orch.run(
        do_add=False,
        list_only=False,
        limit=None,
        cfg=SimpleNamespace(steam_api_key="k", steam_id="7656"),
        types=frozenset({"games"}),
    )

    assert seen == {
        "api_key": "k",
        "steam_id": "7656",
        "types": frozenset({"games"}),
    }


# ── add(): resume-skip + limit + cm_session=None ────────────────────────────


def test_add_skips_already_processed_ids(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_state(monkeypatch, tmp_path)
    state_mod.save_candidates([1, 2, 3, 4])
    state_mod.mark_added(1)
    state_mod.mark_refused(2)
    state_mod.mark_error(3)

    captured = {}

    def fake_add_licenses(client, appids, **_k):
        captured["appids"] = appids
        return orch.licenses.AddResult(added=appids)

    monkeypatch.setattr(orch.licenses, "add_licenses", fake_add_licenses)
    monkeypatch.setattr(orch, "cm_session", _fake_cm_session(_FakeClient({})))

    result = orch.add()

    assert captured["appids"] == [4]  # только 4 не обработан
    assert result.added == [4]
    assert state_mod.load_added_ids() == {1, 4}


def test_add_respects_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_state(monkeypatch, tmp_path)
    state_mod.save_candidates([1, 2, 3])

    captured = {}

    def fake_add_licenses(client, appids, **_k):
        captured["appids"] = appids
        return orch.licenses.AddResult(added=appids)

    monkeypatch.setattr(orch.licenses, "add_licenses", fake_add_licenses)
    monkeypatch.setattr(orch, "cm_session", _fake_cm_session(_FakeClient({})))

    orch.add(limit=2)

    assert captured["appids"] == [1, 2]


def test_add_no_pending_returns_empty_without_cm_login(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_state(monkeypatch, tmp_path)
    state_mod.save_candidates([1])
    state_mod.mark_added(1)

    def _boom(*_a, **_k):
        raise AssertionError("cm_session не должен вызываться без кандидатов")

    monkeypatch.setattr(orch, "cm_session", _boom)

    result = orch.add()

    assert result == orch.licenses.AddResult()


def test_add_cm_login_failed_does_not_persist_candidates_as_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_state(monkeypatch, tmp_path)
    state_mod.save_candidates([1, 2])
    monkeypatch.setattr(orch, "cm_session", _fake_cm_session(None))

    result = orch.add()

    assert result.error == [1, 2]  # в отчёте они есть
    assert state_mod.load_error_ids() == set()  # но терминально не помечены


def test_add_passes_free_journal_to_add_licenses(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_state(monkeypatch, tmp_path)
    state_mod.save_candidates([1])
    monkeypatch.setattr(orch, "cm_session", _fake_cm_session(_FakeClient({})))
    seen: dict = {}

    def fake_add_licenses(client, appids, **kw):
        seen.update(kw)
        return orch.licenses.AddResult()

    monkeypatch.setattr(orch.licenses, "add_licenses", fake_add_licenses)

    orch.add()

    assert seen["journal"].source == "free"


def test_add_wires_working_persist_callback_to_add_licenses(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Живая находка (аудит 2026-08-10, №1): батч-персист ПОСЛЕ add_licenses()
    # терял всё накопленное при жёстком килле процесса посреди многоминутного
    # retry-шторма (Steam-то лицензию уже выдал, а added.txt — нет).
    # add_licenses теперь зовёт persist инкрементально по каждому решённому
    # appid батча; здесь проверяем, что orch.add() передаёт ему РАБОЧИЙ
    # callback, реально пишущий в id-файлы, а не заглушку.
    _patch_state(monkeypatch, tmp_path)
    state_mod.save_candidates([1, 2, 3])
    captured = {}

    def fake_add_licenses(client, appids, **kw):
        captured["persist"] = kw["persist"]
        # Симулируем жёсткий килл ДО возврата add_licenses: persist уже был
        # вызван для appid=1, но функция никогда не вернёт AddResult.
        kw["persist"](1, "added")
        raise SystemExit("имитация жёсткого килла процесса")

    monkeypatch.setattr(orch.licenses, "add_licenses", fake_add_licenses)
    monkeypatch.setattr(orch, "cm_session", _fake_cm_session(_FakeClient({})))

    with pytest.raises(SystemExit):
        orch.add()

    # appid=1 пережил "килл" — persist успел записать его ДО исключения.
    assert state_mod.load_added_ids() == {1}


# ── run(): dry-run / --add / --list ветвление ────────────────────────────────


def test_run_list_only_does_not_call_discover(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_state(monkeypatch, tmp_path)
    state_mod.save_candidates([1, 2])

    def _boom(**_k):
        raise AssertionError("discover не должен вызываться при --list")

    monkeypatch.setattr(orch, "discover", _boom)

    orch.run(
        do_add=False,
        list_only=True,
        limit=None,
        cfg=SimpleNamespace(),
    )


def test_run_dry_run_reports_without_adding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_state(monkeypatch, tmp_path)
    monkeypatch.setattr(orch, "discover", lambda **_k: [1, 2, 3])

    captured = {}
    monkeypatch.setattr(
        orch.report,
        "report_result",
        lambda **kw: captured.update(kw),
    )

    def _boom(**_k):
        raise AssertionError("add не должен вызываться без --add")

    monkeypatch.setattr(orch, "add", _boom)

    orch.run(
        do_add=False,
        list_only=False,
        limit=None,
        cfg=SimpleNamespace(),
    )

    assert captured["status"] == "dry_run"
    assert captured["added"] == 3


def test_run_add_reports_ok(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_state(monkeypatch, tmp_path)
    monkeypatch.setattr(orch, "discover", lambda **_k: [1, 2])
    monkeypatch.setattr(
        orch,
        "add",
        lambda **_k: orch.licenses.AddResult(added=[1, 2]),
    )

    captured = {}
    monkeypatch.setattr(
        orch.report, "report_result", lambda **kw: captured.update(kw)
    )

    orch.run(
        do_add=True,
        list_only=False,
        limit=None,
        cfg=SimpleNamespace(),
    )

    assert captured["status"] == "ok"
    assert captured["added"] == 2


def test_run_add_session_dead_propagates_to_report(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Слепая зона аудита 2026-08-10: add_licenses абортит на мёртвой
    # CM-сессии (session_dead=True) — run() обязан честно донести это до
    # report_result, а не молча потерять сигнал по дороге.
    _patch_state(monkeypatch, tmp_path)
    monkeypatch.setattr(orch, "discover", lambda **_k: [1, 2])
    monkeypatch.setattr(
        orch,
        "add",
        lambda **_k: orch.licenses.AddResult(added=[1], session_dead=True),
    )

    captured = {}
    monkeypatch.setattr(
        orch.report, "report_result", lambda **kw: captured.update(kw)
    )

    orch.run(
        do_add=True,
        list_only=False,
        limit=None,
        cfg=SimpleNamespace(),
    )

    assert captured["session_dead"] is True


def test_run_add_exception_reports_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_state(monkeypatch, tmp_path)
    monkeypatch.setattr(orch, "discover", lambda **_k: [1, 2])

    def _boom(**_k):
        raise RuntimeError("сеть упала")

    monkeypatch.setattr(orch, "add", _boom)

    captured = {}
    monkeypatch.setattr(
        orch.report, "report_result", lambda **kw: captured.update(kw)
    )

    orch.run(
        do_add=True,
        list_only=False,
        limit=None,
        cfg=SimpleNamespace(),
    )

    assert captured["status"] == "error"


def test_run_add_keyboard_interrupt_reports_interrupted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_state(monkeypatch, tmp_path)
    monkeypatch.setattr(orch, "discover", lambda **_k: [1, 2])

    def _boom(**_k):
        raise KeyboardInterrupt()

    monkeypatch.setattr(orch, "add", _boom)

    captured = {}
    monkeypatch.setattr(
        orch.report, "report_result", lambda **kw: captured.update(kw)
    )

    orch.run(
        do_add=True,
        list_only=False,
        limit=None,
        cfg=SimpleNamespace(),
    )

    assert captured["status"] == "interrupted"


def test_run_dry_run_discover_keyboard_interrupt_reports_interrupted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_state(monkeypatch, tmp_path)

    def _boom(**_k):
        raise KeyboardInterrupt()

    monkeypatch.setattr(orch, "discover", _boom)

    captured = {}
    monkeypatch.setattr(
        orch.report, "report_result", lambda **kw: captured.update(kw)
    )

    orch.run(
        do_add=False,
        list_only=False,
        limit=None,
        cfg=SimpleNamespace(),
    )

    assert captured["status"] == "interrupted"


def test_run_add_discover_exception_reports_error_without_calling_add(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_state(monkeypatch, tmp_path)

    def _boom(**_k):
        raise RuntimeError("сеть упала")

    monkeypatch.setattr(orch, "discover", _boom)

    def _assert_not_called(**_k):
        raise AssertionError("add не должен вызываться, если discover упал")

    monkeypatch.setattr(orch, "add", _assert_not_called)

    captured = {}
    monkeypatch.setattr(
        orch.report, "report_result", lambda **kw: captured.update(kw)
    )

    orch.run(
        do_add=True,
        list_only=False,
        limit=None,
        cfg=SimpleNamespace(),
    )

    assert captured["status"] == "error"
    assert captured["added"] == 0


def test_run_add_stop_reasons_reach_report(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_state(monkeypatch, tmp_path)
    monkeypatch.setattr(orch, "discover", lambda **_k: [1, 2])
    monkeypatch.setattr(
        orch,
        "add",
        lambda **_k: orch.licenses.AddResult(
            deferred=[1, 2], stalled=True, no_grant=True, rate_limited=True
        ),
    )

    captured = {}
    monkeypatch.setattr(
        orch.report, "report_result", lambda **kw: captured.update(kw)
    )

    orch.run(
        do_add=True,
        list_only=False,
        limit=None,
        cfg=SimpleNamespace(),
    )

    assert captured["stalled"] is True
    assert captured["no_grant"] is True
    assert captured["rate_limited"] is True
    assert captured["deferred"] == 2


# ── report.report_result переживает BaseException (аудит 2026-08-10) ───────
# Найдено формальным аудитом: голый top-level report.report_result(...) не
# обёрнут в try/except — третий Ctrl+C (BaseException) ровно на этапе отчёта
# (внутри toast()/send_telegram()) даёт сырой трейсбек вместо уже честно
# посчитанного статуса. Тот же паттерн, что boost_playtime.py (полиш v1.14.1), и
# app/wishlist/orchestrate.py (тот же баг, найден там же).


def test_run_add_report_result_raises_does_not_crash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_state(monkeypatch, tmp_path)
    monkeypatch.setattr(orch, "discover", lambda **_k: [1, 2])
    monkeypatch.setattr(
        orch, "add", lambda **_k: orch.licenses.AddResult(added=[1, 2])
    )

    def _boom(**_kw):
        raise KeyboardInterrupt()  # третий Ctrl+C — BaseException, не Exception

    monkeypatch.setattr(orch.report, "report_result", _boom)

    orch.run(
        do_add=True,
        list_only=False,
        limit=None,
        cfg=SimpleNamespace(),
    )  # не должно поднять исключение


def test_run_dry_run_report_result_raises_does_not_crash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_state(monkeypatch, tmp_path)
    monkeypatch.setattr(orch, "discover", lambda **_k: [1, 2, 3])

    def _boom(**_kw):
        raise SystemExit(1)  # тоже BaseException, не Exception

    monkeypatch.setattr(orch.report, "report_result", _boom)

    orch.run(
        do_add=False,
        list_only=False,
        limit=None,
        cfg=SimpleNamespace(),
    )  # не должно поднять исключение


# ── --saved: добавление из найденного списка, без обхода каталога ───────────
# Обход каталога игр — это сотни запросов GetItems; раз в час он не нужен.


def test_run_saved_adds_without_discovery(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_state(monkeypatch, tmp_path)

    def _boom(**_k):
        raise AssertionError("discover не должен вызываться с --saved")

    monkeypatch.setattr(orch, "discover", _boom)
    seen: dict = {}
    monkeypatch.setattr(
        orch,
        "add",
        lambda **kw: seen.update(kw) or orch.licenses.AddResult(added=[1]),
    )
    captured: dict = {}
    monkeypatch.setattr(
        orch.report, "report_result", lambda **kw: captured.update(kw)
    )

    orch.run(
        do_add=True,
        list_only=False,
        limit=7,
        cfg=SimpleNamespace(),
        use_saved=True,
    )

    assert seen == {"limit": 7}
    assert captured["status"] == "ok"
    assert captured["added"] == 1


def test_add_does_not_ask_for_what_is_in_the_library(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Живой случай 01.12.2026: вход в discover не удался, owned не вычелся, и
    # add запросил уже имеющееся — Steam отвечал на такие «выдано»/«отказ».
    _patch_state(monkeypatch, tmp_path)
    state_mod.save_candidates([1, 2, 3, 4])
    monkeypatch.setattr(
        orch, "cm_session", _fake_cm_session(_FakeClient({100: object()}))
    )
    monkeypatch.setattr(
        orch,
        "expand_packages_to_apps",
        lambda _p, packages: [1, 3] if packages == {100} else [999999],
    )
    captured: dict = {}

    def fake_add_licenses(client, appids, **_k):
        captured["appids"] = appids
        return orch.licenses.AddResult()

    monkeypatch.setattr(orch.licenses, "add_licenses", fake_add_licenses)

    orch.add(limit=1)

    assert captured["appids"] == [2]  # limit — после вычета имеющегося


def test_add_with_nothing_left_requests_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_state(monkeypatch, tmp_path)
    state_mod.save_candidates([1, 2])
    monkeypatch.setattr(orch, "cm_session", _fake_cm_session(_FakeClient({})))
    monkeypatch.setattr(orch, "expand_packages_to_apps", lambda _p, _k: [1, 2])

    def _boom(*_a, **_k):
        raise AssertionError("запрашивать нечего")

    monkeypatch.setattr(orch.licenses, "add_licenses", _boom)

    assert orch.add() == orch.licenses.AddResult()


def test_add_without_steam_folder_does_not_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_state(monkeypatch, tmp_path)
    state_mod.save_candidates([1])
    monkeypatch.setattr(orch, "find_steam_path", lambda: None)

    def _boom(*_a, **_k):
        raise AssertionError("без вычета имеющегося входить незачем")

    monkeypatch.setattr(orch, "cm_session", _boom)

    with pytest.raises(RuntimeError, match="Папка Steam не найдена"):
        orch.add()


def test_add_with_unknown_library_does_not_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_state(monkeypatch, tmp_path)
    state_mod.save_candidates([1])
    monkeypatch.setattr(orch, "cm_session", _fake_cm_session(_FakeClient({})))
    monkeypatch.setattr(orch, "expand_packages_to_apps", lambda _p, _k: [])

    def _boom(*_a, **_k):
        raise AssertionError("библиотека неизвестна — запрашивать нельзя")

    monkeypatch.setattr(orch.licenses, "add_licenses", _boom)

    # Не исключение: ночной цикл останавливается на трейсбеке, а список
    # лицензий иногда не приходит разово (01.12.2026, 2 входа из 4).
    result = orch.add()

    assert result.error == [1]
    assert state_mod.load_error_ids() == set()
