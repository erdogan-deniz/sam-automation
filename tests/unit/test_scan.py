"""Сверка библиотеки и безопасное обновление all.txt."""

from __future__ import annotations

from pathlib import Path

import pytest

import scripts.scan_library as scan
from app.config import Config
from app.steam import steam_api

_STEAM_ID = "76561197960287930"


def _setup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    vdf: list[int],
    api: list[int],
    cm: list[int],
    all_txt: str | None = None,
) -> Path:
    """Патчит источники и внешние зависимости scan; возвращает путь all.txt."""
    all_path = tmp_path / "all.txt"
    if all_txt is not None:
        all_path.write_text(all_txt, encoding="utf-8")

    # scan делает `from app.cache import ALL_IDS_FILE` — патчим именно
    # биндинг в scan (тот же объект читается и для prev_ids, и для записи).
    monkeypatch.setattr(scan, "ALL_IDS_FILE", all_path)
    monkeypatch.setattr(scan, "setup_logging", lambda **k: None)
    monkeypatch.setattr(
        scan,
        "load_config",
        lambda: Config(steam_api_key="key", steam_id=_STEAM_ID),
    )
    monkeypatch.setattr(scan, "validate", lambda cfg: None)
    monkeypatch.setattr(scan, "find_steam_path", lambda: "")
    monkeypatch.setattr(scan, "resolve_steam_id", lambda key, sid: sid)
    monkeypatch.setattr(scan, "_read_vdf_ids", lambda p, sid: (vdf, True))
    monkeypatch.setattr(
        scan, "_read_api_ids", lambda key, sid, **kw: (api, True)
    )
    monkeypatch.setattr(scan, "_read_cm_ids", lambda p, sid, **kw: (cm, True))
    return all_path


# ── (a) слияние + дедуп + числовая сортировка на диске ──────────────────────


def test_merge_dedup_writes_numeric_sorted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    all_path = _setup(
        monkeypatch, tmp_path, vdf=[10, 730], api=[730, 440], cm=[440, 999]
    )
    scan.main()
    assert all_path.read_text(encoding="utf-8") == "10\n440\n730\n999\n"


@pytest.mark.parametrize("allow", [True, False])
def test_partial_preserves_even_small_losses_and_adds_new(
    monkeypatch, tmp_path, allow
):
    previous = "".join(f"{i}\n" for i in range(1, 101))
    path = _setup(
        monkeypatch,
        tmp_path,
        vdf=[*range(1, 98), 101, 102, 103],
        api=[],
        cm=[],
        all_txt=previous,
    )
    for _ in range(2):
        with pytest.raises(SystemExit) as exc:
            scan.main(allow_shrink=allow)
        assert exc.value.code == 2
        assert path.read_text() == previous + "101\n102\n103\n"


def test_removal_requires_explicit_full_scan(monkeypatch, tmp_path):
    path = _setup(
        monkeypatch, tmp_path, vdf=[1], api=[1], cm=[1], all_txt="1\n2\n3\n"
    )
    scan.main()
    assert path.read_text() == "1\n2\n3\n"
    scan.main(allow_shrink=True, dry_run=True)
    assert path.read_text() == "1\n2\n3\n"
    scan.main(allow_shrink=True)
    assert path.read_text() == "1\n"


def test_partial_nonempty_cm_blocks_removal(monkeypatch, tmp_path):
    path = _setup(
        monkeypatch, tmp_path, vdf=[1], api=[1], cm=[1], all_txt="2\n"
    )
    monkeypatch.setattr(scan, "_read_cm_ids", lambda *a, **kw: ([3], False))
    with pytest.raises(SystemExit) as exc:
        scan.main(True)
    assert exc.value.code == 2
    assert path.read_text() == "1\n2\n3\n"


def test_parallel_change_blocks_removal(monkeypatch, tmp_path):
    path = _setup(
        monkeypatch, tmp_path, vdf=[1], api=[1], cm=[1], all_txt="2\n"
    )

    def concurrent(*a, **kw):
        path.write_text("2\n3\n")
        return [1], True

    monkeypatch.setattr(scan, "_read_cm_ids", concurrent)
    with pytest.raises(SystemExit) as exc:
        scan.main(True)
    assert exc.value.code == 2
    assert path.read_text() == "1\n2\n3\n"


@pytest.mark.parametrize("bad", ["oops", "0", "-1"])
def test_bad_previous_is_untouched(monkeypatch, tmp_path, bad):
    path = _setup(monkeypatch, tmp_path, vdf=[1], api=[1], cm=[1], all_txt=bad)
    with pytest.raises(SystemExit) as exc:
        scan.main(True)
    assert exc.value.code == 1
    assert path.read_text() == bad


def test_wrong_cm_account_is_ignored(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    def session(**kw):
        assert kw == dict(interactive=False, token_only=True)
        return nullcontext(SimpleNamespace(steam_id=123, licenses={1: 1}))

    monkeypatch.setattr("app.steam.steam_cm.cm_session", session)
    assert scan._read_cm_ids("steam", _STEAM_ID, dry_run=True) == ([], False)


# ── (c) полностью пустой результат ──────────────────────────────────────────


def test_all_sources_empty_exits_without_write(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    all_path = _setup(monkeypatch, tmp_path, vdf=[], api=[], cm=[])
    with pytest.raises(SystemExit) as exc:
        scan.main()
    assert exc.value.code == 1
    assert not all_path.exists()


# ── (d) атомарность: нет остаточных tmp-файлов ─────────────────────────────


def test_no_leftover_tmp_after_write(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    all_path = _setup(monkeypatch, tmp_path, vdf=[10, 730], api=[440], cm=[999])
    scan.main()
    assert all_path.exists()
    assert list(tmp_path.glob(".all.txt.*.tmp")) == []


# ── (e) _read_api_ids: битая запись не роняет источник ─────────────────────


def test_read_api_ids_skips_records_without_appid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        steam_api,
        "_api_get",
        lambda url: {
            "response": {
                "game_count": 2,
                "games": [{"name": "x"}, {"appid": 730, "name": "y"}],
            }
        },
    )
    captured: dict[int, str] = {}
    monkeypatch.setattr(
        scan, "save_game_names", lambda names: captured.update(names)
    )
    result = scan._read_api_ids("key", _STEAM_ID)
    assert result == ([730], False)
    captured.clear()
    scan._read_api_ids("key", _STEAM_ID, dry_run=True)
    assert not captured
    scan._read_api_ids("key", _STEAM_ID)
    assert captured == {730: "y"}


def test_read_api_ids_name_save_failure_keeps_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        steam_api,
        "_api_get",
        lambda url: {
            "response": {
                "game_count": 2,
                "games": [
                    {"appid": 730, "name": "y"},
                    {"appid": 440, "name": "z"},
                ],
            }
        },
    )

    def _boom(names: dict[int, str]) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(scan, "save_game_names", _boom)
    # Сбой записи имён не должен ронять список App ID.
    result = scan._read_api_ids("key", _STEAM_ID)
    assert result == ([730, 440], True)


# ── (g) resolve_steam_id: отказ → чистый exit(1), пустой id → не резолвим ───


def test_resolve_runtimeerror_exits_without_write(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    all_path = _setup(monkeypatch, tmp_path, vdf=[10], api=[10], cm=[10])

    def _boom(key: str, sid: str) -> str:
        raise RuntimeError("vanity resolve failed")

    monkeypatch.setattr(scan, "resolve_steam_id", _boom)
    with pytest.raises(SystemExit) as exc:
        scan.main()
    assert exc.value.code == 1
    assert not all_path.exists()


def test_resolve_keyerror_exits_cleanly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # resolve_vanity_url делает resp["steamid"]; аномальный ответ Steam
    # (success==1 без steamid) → KeyError. Должен дать чистый exit(1), не трейс.
    all_path = _setup(monkeypatch, tmp_path, vdf=[10], api=[10], cm=[10])

    def _boom(key: str, sid: str) -> str:
        raise KeyError("steamid")

    monkeypatch.setattr(scan, "resolve_steam_id", _boom)
    with pytest.raises(SystemExit) as exc:
        scan.main()
    assert exc.value.code == 1
    assert not all_path.exists()


def test_empty_steam_id_does_not_call_resolve(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Пустой steam_id НЕ резолвим (иначе лишний сетевой вызов вместо локальной
    # ошибки validate «steam_id is missing»).
    _setup(monkeypatch, tmp_path, vdf=[10], api=[10], cm=[10])
    monkeypatch.setattr(
        scan, "load_config", lambda: Config(steam_api_key="key", steam_id="")
    )
    called = {"resolve": False}

    def _track(key: str, sid: str) -> str:
        called["resolve"] = True
        return sid

    monkeypatch.setattr(scan, "resolve_steam_id", _track)
    scan.main()  # validate замокан no-op → main завершится
    assert called["resolve"] is False


# ── (h) CLI: разбор --allow-shrink ─────────────────────────────────────────


def test_parse_args_allow_shrink_flag() -> None:
    assert scan._parse_args(["--dry-run"]).dry_run
    assert scan._parse_args([]).allow_shrink is False
    assert scan._parse_args(["--allow-shrink"]).allow_shrink is True


def test_short_api_salvages_ids_only_for_scan(monkeypatch):
    monkeypatch.setattr(
        steam_api,
        "_api_get",
        lambda url: {"response": {"game_count": 2, "games": [{"appid": 10}]}},
    )
    assert scan._read_api_ids("key", _STEAM_ID, dry_run=True) == ([10], False)
    with pytest.raises(RuntimeError):
        steam_api.fetch_owned_games("key", _STEAM_ID)
