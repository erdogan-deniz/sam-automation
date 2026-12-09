"""Тесты для app/validator.py."""

from __future__ import annotations

import urllib.error
from contextlib import AbstractContextManager
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from app.config import Config
from app.validator import (
    _check_file_paths,
    _check_numeric_bounds,
    _check_required_fields,
    _check_steam_api,
    validate,
)

# ── _check_required_fields ────────────────────────────────────────────────


def test_required_fields_both_missing() -> None:
    cfg = Config()
    errors = _check_required_fields(cfg)
    assert "steam_api_key is missing" in errors
    assert "steam_id is missing" in errors


def test_required_fields_api_key_missing() -> None:
    cfg = Config(steam_id="76561198000000000")
    errors = _check_required_fields(cfg)
    assert "steam_api_key is missing" in errors
    assert len(errors) == 1


def test_required_fields_steam_id_missing() -> None:
    cfg = Config(steam_api_key="mykey")
    errors = _check_required_fields(cfg)
    assert "steam_id is missing" in errors
    assert len(errors) == 1


def test_required_fields_both_present() -> None:
    cfg = Config(steam_api_key="mykey", steam_id="76561198000000000")
    assert _check_required_fields(cfg) == []


# ── _check_file_paths ─────────────────────────────────────────────────────


def test_file_paths_game_ids_file_missing(tmp_path: Path) -> None:
    cfg = Config(game_ids_file=str(tmp_path / "nonexistent.txt"))
    errors = _check_file_paths(cfg)
    assert any("game_ids_file not found" in e for e in errors)


def test_file_paths_game_ids_file_exists(tmp_path: Path) -> None:
    f = tmp_path / "ids.txt"
    f.write_text("440\n", encoding="utf-8")
    cfg = Config(game_ids_file=str(f))
    assert _check_file_paths(cfg) == []


def test_file_paths_steam_path_missing(tmp_path: Path) -> None:
    cfg = Config(steam_path=str(tmp_path / "nosteam"))
    errors = _check_file_paths(cfg)
    assert any("steam_path not found" in e for e in errors)


def test_file_paths_steam_path_exists(tmp_path: Path) -> None:
    cfg = Config(steam_path=str(tmp_path))
    assert _check_file_paths(cfg) == []


def test_file_paths_steam_path_empty_string_skipped() -> None:
    # Empty string = auto-detect, must not be checked
    cfg = Config(steam_path="")
    assert _check_file_paths(cfg) == []


def test_file_paths_sam_exe_missing_is_not_an_error(tmp_path: Path) -> None:
    # Отсутствующий SAM.Game.exe скачивает ensure_sam (README: «downloaded
    # automatically if missing»). validate() вызывается РАНЬШЕ ensure_sam во
    # всех трёх SAM-скриптах — ошибка тут обрывала первый запуск до скачивания.
    cfg = Config(sam_game_exe_path=str(tmp_path / "SAM.Game.exe"))
    assert _check_file_paths(cfg) == []


def test_file_paths_sam_exe_exists(tmp_path: Path) -> None:
    exe = tmp_path / "SAM.Game.exe"
    exe.write_bytes(b"")
    cfg = Config(sam_game_exe_path=str(exe))
    assert _check_file_paths(cfg) == []


def test_file_paths_sam_exe_empty_string_skipped() -> None:
    # Empty string = auto-download, must not be checked
    cfg = Config(sam_game_exe_path="")
    assert _check_file_paths(cfg) == []


def test_file_paths_all_unset() -> None:
    # Nothing set = nothing to check
    cfg = Config()
    assert _check_file_paths(cfg) == []


# ── _check_numeric_bounds (playtime/cards) ───────────────────────────────


def test_bounds_default_config_ok() -> None:
    # Дефолтный конфиг обязан проходить (idle=120, target=3, stagger=3.0).
    assert _check_numeric_bounds(Config()) == []


def test_bounds_idle_duration_zero() -> None:
    errors = _check_numeric_bounds(Config(playtime_idle_duration=0))
    assert any("playtime_idle_duration" in e for e in errors)


def test_bounds_target_minutes_zero() -> None:
    errors = _check_numeric_bounds(Config(playtime_target_minutes=0))
    assert any("playtime_target_minutes" in e for e in errors)


def test_bounds_launch_stagger_negative() -> None:
    errors = _check_numeric_bounds(Config(launch_stagger=-1.0))
    assert any("launch_stagger" in e for e in errors)


def test_bounds_playtime_concurrent_zero() -> None:
    errors = _check_numeric_bounds(Config(playtime_concurrent_games=0))
    assert any("playtime_concurrent_games" in e for e in errors)


# Баг (Medium, аудит 2026-08-10): max_consecutive_errors/between_games_delay
# не входили в _check_numeric_bounds, в отличие от соседних полей того же
# класса риска (launch_stagger). 0/отрицательное max_consecutive_errors
# мгновенно триггерит SAMTooManyErrors на первой же ошибке (ErrorTracker:
# self._consecutive(1) >= max_consecutive(0)); отрицательный
# between_games_delay роняет time.sleep() необработанным ValueError без
# честного отчёта validate().


def test_bounds_max_consecutive_errors_zero() -> None:
    errors = _check_numeric_bounds(Config(max_consecutive_errors=0))
    assert any("max_consecutive_errors" in e for e in errors)


def test_bounds_max_consecutive_errors_negative() -> None:
    errors = _check_numeric_bounds(Config(max_consecutive_errors=-1))
    assert any("max_consecutive_errors" in e for e in errors)


def test_bounds_between_games_delay_negative() -> None:
    errors = _check_numeric_bounds(Config(between_games_delay=-1.0))
    assert any("between_games_delay" in e for e in errors)


def test_bounds_between_games_delay_nan() -> None:
    errors = _check_numeric_bounds(Config(between_games_delay=float("nan")))
    assert any("between_games_delay" in e for e in errors)


def test_bounds_between_games_delay_too_high() -> None:
    errors = _check_numeric_bounds(Config(between_games_delay=7200.0))
    assert any("between_games_delay" in e for e in errors)


# ── _check_steam_api ──────────────────────────────────────────────────────


def test_steam_api_error_hides_api_key() -> None:
    import http.client

    cfg = Config(steam_api_key="SECRET123", steam_id="my name")
    err = http.client.InvalidURL(
        "URL can't contain control characters. "
        "'/ISteamUser/GetPlayerSummaries/v0002/?key=SECRET123&steamids=my name'"
    )
    with patch("urllib.request.urlopen", side_effect=err):
        errors = _check_steam_api(cfg)
    assert errors
    assert all("SECRET123" not in e for e in errors)


def test_steam_api_quotes_steam_id() -> None:
    body = b'{"response":{"players":[{"steamid":"1"}]}}'
    cfg = Config(steam_api_key="key", steam_id="my name")
    with patch(
        "urllib.request.urlopen", return_value=_make_response(body)
    ) as op:
        _check_steam_api(cfg)
    assert op.call_args[0][0].endswith("steamids=my%20name")


def _make_response(body: bytes) -> MagicMock:
    """Создаёт mock ответа urllib.request.urlopen с заданным телом."""
    resp = MagicMock()
    resp.read.return_value = body
    resp.__enter__ = lambda s: s
    resp.__exit__ = MagicMock(return_value=False)
    return resp


def test_steam_api_valid() -> None:
    body = b'{"response":{"players":[{"steamid":"76561198000000000"}]}}'
    cfg = Config(steam_api_key="key", steam_id="76561198000000000")
    with patch("urllib.request.urlopen", return_value=_make_response(body)):
        assert _check_steam_api(cfg) == []


def test_steam_api_empty_players() -> None:
    body = b'{"response":{"players":[]}}'
    cfg = Config(steam_api_key="badkey", steam_id="76561198000000000")
    with patch("urllib.request.urlopen", return_value=_make_response(body)):
        errors = _check_steam_api(cfg)
        assert any("invalid or Steam ID not found" in e for e in errors)


def test_steam_api_rate_limited() -> None:
    cfg = Config(steam_api_key="key", steam_id="76561198000000000")
    with patch(
        "urllib.request.urlopen",
        side_effect=urllib.error.HTTPError(
            None, 429, "Too Many Requests", {}, None
        ),
    ):
        errors = _check_steam_api(cfg)
        assert any("rate limited" in e for e in errors)


def test_steam_api_unexpected_status() -> None:
    cfg = Config(steam_api_key="key", steam_id="76561198000000000")
    with patch(
        "urllib.request.urlopen",
        side_effect=urllib.error.HTTPError(
            None, 500, "Internal Server Error", {}, None
        ),
    ):
        errors = _check_steam_api(cfg)
        assert any("HTTP 500" in e for e in errors)


def test_steam_api_network_error() -> None:
    cfg = Config(steam_api_key="key", steam_id="76561198000000000")
    with patch(
        "urllib.request.urlopen",
        side_effect=urllib.error.URLError("connection refused"),
    ):
        errors = _check_steam_api(cfg)
        assert any("Could not reach Steam API" in e for e in errors)


# ── validate() orchestrator ───────────────────────────────────────────────


def _valid_cfg() -> Config:
    """Возвращает минимально валидный конфиг с ключом и Steam ID."""
    return Config(steam_api_key="key", steam_id="76561198000000000")


def _api_ok() -> AbstractContextManager:
    """Патч urllib.request.urlopen с успешным ответом Steam API."""
    body = b'{"response":{"players":[{"steamid":"76561198000000000"}]}}'
    return patch("urllib.request.urlopen", return_value=_make_response(body))


def test_validate_passes_with_valid_config() -> None:
    cfg = _valid_cfg()
    with _api_ok():
        validate(cfg)  # must not raise or exit


def test_validate_exits_on_missing_api_key() -> None:
    cfg = Config(steam_id="76561198000000000")
    with pytest.raises(SystemExit):
        validate(cfg)


def test_validate_exits_on_missing_steam_id() -> None:
    cfg = Config(steam_api_key="key")
    with pytest.raises(SystemExit):
        validate(cfg)


def test_validate_phase2_skipped_when_phase1_fails() -> None:
    cfg = Config()
    with (
        patch("urllib.request.urlopen") as mock_urlopen,
        pytest.raises(SystemExit),
    ):
        validate(cfg)
    mock_urlopen.assert_not_called()


def test_validate_exits_on_invalid_api_key() -> None:
    cfg = _valid_cfg()
    body = b'{"response":{"players":[]}}'
    with (
        patch("urllib.request.urlopen", return_value=_make_response(body)),
        pytest.raises(SystemExit),
    ):
        validate(cfg)


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _: None)
