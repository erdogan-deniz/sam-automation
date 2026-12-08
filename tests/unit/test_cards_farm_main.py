"""Тесты оркестрации main() cards/farm — порядок resolve/validate.

Зеркало test_boost_main.py/test_farm_main.py: тот же класс бага (RA-B) —
cards/farm_cards.py резолвил steam_id (vanity/URL → ID64) ПОСЛЕ validate(), а не
до, в отличие от остальных четырёх SAM/library-скриптов проекта.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

_CARDS_FARM_PATH = (
    Path(__file__).resolve().parents[2] / "scripts" / "cards" / "farm_cards.py"
)


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "cards_farm_under_test_main", _CARDS_FARM_PATH
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cards_farm = _load()


def _cfg(**over: object) -> SimpleNamespace:
    base = {
        "steam_api_key": "k",
        "steam_id": "gabelogannewell",
        "sam_game_exe_path": "x",
    }
    base.update(over)
    return SimpleNamespace(**base)


def _stub_main_deps(monkeypatch, cfg, order, seen) -> None:  # type: ignore[no-untyped-def]
    """Мокает внешние зависимости main(), записывает порядок resolve/validate.

    check_steam_running → False, поэтому main дойдёт до sys.exit(1) сразу
    после resolve/validate, не трогая SAM/веб-куки.
    """
    monkeypatch.setattr(sys, "argv", ["farm_cards.py"])
    monkeypatch.setattr(cards_farm, "setup_logging", lambda *a, **k: None)
    monkeypatch.setattr(cards_farm, "load_config", lambda: cfg)
    monkeypatch.setattr(cards_farm, "acquire_run_lock", lambda name: None)
    monkeypatch.setattr(cards_farm.atexit, "register", lambda f: None)
    monkeypatch.setattr(cards_farm, "check_steam_running", lambda: False)

    def fake_resolve(api_key, sid):  # type: ignore[no-untyped-def]
        order.append("resolve")
        return "76561197960287930"

    def fake_validate(c):  # type: ignore[no-untyped-def]
        order.append("validate")
        seen["validate_steam_id"] = c.steam_id

    monkeypatch.setattr(cards_farm, "resolve_steam_id", fake_resolve)
    monkeypatch.setattr(cards_farm, "validate", fake_validate)


def test_main_resolves_steam_id_before_validate(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # RA-B: validate шлёт steam_id в GetPlayerSummaries, которому нужен
    # числовой ID64. cards/farm_cards.py резолвил vanity/URL ПОСЛЕ validate —
    # ложное «API key invalid» для любого пользователя с vanity/URL steam_id
    # (документированный README формат) до того, как резолв вообще случится.
    order: list[str] = []
    seen: dict[str, str] = {}
    _stub_main_deps(monkeypatch, _cfg(steam_id="gabelogannewell"), order, seen)

    with pytest.raises(SystemExit):
        cards_farm.main()

    assert order == ["resolve", "validate"]  # resolve ПЕРЕД validate
    assert seen["validate_steam_id"] == "76561197960287930"


def test_main_empty_steam_id_not_resolved(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # Пустой steam_id НЕ резолвим (лишний сетевой вызов) — пусть validate
    # выдаст локальную ошибку «steam_id is missing».
    order: list[str] = []
    seen: dict[str, str] = {}
    _stub_main_deps(monkeypatch, _cfg(steam_id=""), order, seen)

    with pytest.raises(SystemExit):
        cards_farm.main()

    assert "resolve" not in order  # пустой id не резолвится
    assert order == ["validate"]


def test_main_resolve_failure_exits_cleanly(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # Сбой резолва (сеть/неуспех vanity) → чистый sys.exit(1), не сырой
    # трейсбек, и до validate НЕ доходим.
    order: list[str] = []
    seen: dict[str, str] = {}
    _stub_main_deps(monkeypatch, _cfg(steam_id="badvanity"), order, seen)

    def boom(api_key, sid):  # type: ignore[no-untyped-def]
        raise RuntimeError("vanity не резолвится")

    monkeypatch.setattr(cards_farm, "resolve_steam_id", boom)

    with pytest.raises(SystemExit) as exc:
        cards_farm.main()

    assert exc.value.code == 1
    assert "validate" not in order  # до validate не дошли


def _stub_discovery_deps(monkeypatch, cfg, cookie_calls, discover_calls):  # type: ignore[no-untyped-def]
    """Мокает main() до вызова fetch_games_with_card_drops включительно.

    check_steam_running → True (в отличие от _stub_main_deps), чтобы дойти
    до обнаружения игр с card drops.
    """
    monkeypatch.setattr(sys, "argv", ["farm_cards.py"])
    monkeypatch.setattr(cards_farm, "setup_logging", lambda *a, **k: None)
    monkeypatch.setattr(cards_farm, "load_config", lambda: cfg)
    monkeypatch.setattr(cards_farm, "acquire_run_lock", lambda name: None)
    monkeypatch.setattr(cards_farm.atexit, "register", lambda f: None)
    monkeypatch.setattr(cards_farm, "check_steam_running", lambda: True)
    monkeypatch.setattr(cards_farm, "resolve_steam_id", lambda key, sid: sid)
    monkeypatch.setattr(cards_farm, "validate", lambda c: None)
    monkeypatch.setattr(cards_farm, "ensure_sam", lambda path: path)

    def fake_get_cookies(steam_id, **kw):  # type: ignore[no-untyped-def]
        cookie_calls.append(kw.get("interactive", "default"))
        return {"n": len(cookie_calls)}

    monkeypatch.setattr(cards_farm, "get_web_cookies", fake_get_cookies)


# Баг (Medium, аудит 2026-08-10): AuthError (протухшие куки) от
# fetch_games_with_card_drops не отличался от честного "пагинация
# закончилась" — main() докладывал ложное "всё уже собрано" вместо
# обновления куки/честной ошибки.


def test_main_refreshes_cookies_on_auth_error_and_retries(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    cookie_calls: list[object] = []
    discover_calls: list[dict] = []
    _stub_discovery_deps(
        monkeypatch, _cfg(steam_id="76561197960287930"), cookie_calls, []
    )

    def fake_discover(cookies, steam_id):  # type: ignore[no-untyped-def]
        discover_calls.append(cookies)
        if len(discover_calls) == 1:
            raise cards_farm.AuthError("403: сессия истекла")
        return [(730, 5)]

    monkeypatch.setattr(
        cards_farm, "fetch_games_with_card_drops", fake_discover
    )

    loop_args: dict = {}

    def fake_loop(games, cfg, cookies, steam_id):  # type: ignore[no-untyped-def]
        loop_args["games"] = games
        loop_args["cookies"] = cookies

    monkeypatch.setattr(cards_farm, "_farm_loop", fake_loop)

    cards_farm.main()

    assert len(discover_calls) == 2  # первая попытка + повтор после обновления
    assert cookie_calls == [
        "default",
        False,
    ]  # 2й вызов — неинтерактивный refresh
    assert loop_args["games"] == [(730, 5)]
    assert loop_args["cookies"] == {
        "n": 2
    }  # свежие куки после refresh, не старые


def test_main_exits_honestly_if_session_still_dead_after_refresh(
    monkeypatch,
) -> None:  # type: ignore[no-untyped-def]
    cookie_calls: list[object] = []
    _stub_discovery_deps(
        monkeypatch, _cfg(steam_id="76561197960287930"), cookie_calls, []
    )

    def always_auth_error(cookies, steam_id):  # type: ignore[no-untyped-def]
        raise cards_farm.AuthError("403: сессия истекла")

    monkeypatch.setattr(
        cards_farm, "fetch_games_with_card_drops", always_auth_error
    )
    monkeypatch.setattr(
        cards_farm,
        "_farm_loop",
        lambda *a, **k: pytest.fail("не должен дойти до _farm_loop"),
    )

    with pytest.raises(SystemExit) as exc:
        cards_farm.main()

    assert exc.value.code == 1  # честная ошибка, НЕ "всё уже собрано" (code 0)


def test_excluded_games_are_not_launched(monkeypatch):
    cfg = _cfg(steam_id="76561197960287930")
    cfg.exclude_ids = [10]
    _stub_discovery_deps(monkeypatch, cfg, [], [])
    monkeypatch.setattr(
        cards_farm, "fetch_games_with_card_drops", lambda *_: [(10, 1), (20, 2)]
    )
    seen = []
    monkeypatch.setattr(
        cards_farm, "_farm_loop", lambda games, *args: seen.extend(games)
    )
    cards_farm.main()
    assert seen == [(20, 2)]


def test_incomplete_discovery_stops_before_farming(monkeypatch):
    calls = []
    _stub_discovery_deps(
        monkeypatch, _cfg(steam_id="76561197960287930"), calls, []
    )

    def fail(*args):
        raise RuntimeError("missing page")

    monkeypatch.setattr(cards_farm, "fetch_games_with_card_drops", fail)
    monkeypatch.setattr(
        cards_farm, "_farm_loop", lambda *args: pytest.fail("incomplete")
    )
    with pytest.raises(SystemExit) as exc:
        cards_farm.main()
    assert exc.value.code == 1
    assert len(calls) == 1
