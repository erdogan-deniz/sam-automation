"""Тесты поведения app/steam/steam_api.py (форма ответа + 429-ретрай).

Сетевое-хардненинг _api_get (OSError/HTTPException/не-JSON) покрыт в
test_network_hardening.py; здесь — фильтр битых записей, ограниченный ретрай
на HTTP 429 и honest-warning при game_count>0 с пустым списком games.
"""

from __future__ import annotations

import email.message
import json
import logging
import urllib.error

import pytest

from app.steam import steam_api

_VALID_ID = "76561197960265728"


class _JsonResp:
    """Контекст-менеджер ответа urlopen с валидным JSON-телом."""

    def __init__(self, payload: dict) -> None:
        self._payload = json.dumps(payload).encode("utf-8")

    def __enter__(self) -> _JsonResp:
        return self

    def __exit__(self, *_: object) -> bool:
        return False

    def read(self) -> bytes:
        return self._payload


def _http_error_429(
    retry_after: object | None = None,
) -> urllib.error.HTTPError:
    hdrs = email.message.Message()
    if retry_after is not None:
        hdrs["Retry-After"] = str(retry_after)
    return urllib.error.HTTPError(
        "https://api.steampowered.com/x", 429, "Too Many Requests", hdrs, None
    )


# ── C1: фильтр записей без валидного appid ─────────────────────────────────


def test_fetch_owned_games_filters_records_without_appid(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    payload = {
        "response": {
            "games": [
                {"appid": 10, "name": "A"},
                {"name": "нет appid"},
                {"appid": None, "name": "appid=None"},
                {"appid": 730, "name": "B"},
            ]
        }
    }
    monkeypatch.setattr(steam_api, "_api_get", lambda url: payload)

    with caplog.at_level(logging.WARNING, logger="sam_automation"):
        games = steam_api.fetch_owned_games("key", _VALID_ID)

    # Одна битая запись не роняет источник (потребитель делает g["appid"]).
    assert [g["appid"] for g in games] == [10, 730]
    assert all(g.get("appid") is not None for g in games)


# ── C2: ограниченный ретрай на HTTP 429 с уважением Retry-After ─────────────


def test_api_get_retries_on_429_then_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = {"n": 0}

    def fake_urlopen(*_a: object, **_k: object) -> _JsonResp:
        calls["n"] += 1
        if calls["n"] == 1:
            raise _http_error_429(retry_after=2)
        return _JsonResp({"ok": True})

    sleeps: list[float] = []
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr("time.sleep", lambda s: sleeps.append(s))

    result = steam_api._api_get("https://api.steampowered.com/x")

    assert result == {"ok": True}
    assert calls["n"] == 2  # первый 429, второй успех
    assert sleeps == [2.0]  # уважил Retry-After


def test_api_get_429_bounded_retry_then_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Постоянный 429 → ограниченное число попыток, затем ошибка (не вечно)."""
    calls = {"n": 0}

    def fake_urlopen(*_a: object, **_k: object) -> _JsonResp:
        calls["n"] += 1
        raise _http_error_429(retry_after=1)

    sleeps: list[float] = []
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr("time.sleep", lambda s: sleeps.append(s))

    with pytest.raises(steam_api._RateLimitError):
        steam_api._api_get("https://api.steampowered.com/x")

    assert calls["n"] == steam_api._RATE_LIMIT_ATTEMPTS
    assert len(sleeps) == steam_api._RATE_LIMIT_ATTEMPTS - 1


def test_api_get_caps_excessive_retry_after(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Злой Retry-After (часы) капается разумным потолком, не висим вечно."""
    calls = {"n": 0}

    def fake_urlopen(*_a: object, **_k: object) -> _JsonResp:
        calls["n"] += 1
        if calls["n"] == 1:
            raise _http_error_429(retry_after=9999)
        return _JsonResp({"ok": True})

    sleeps: list[float] = []
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr("time.sleep", lambda s: sleeps.append(s))

    steam_api._api_get("https://api.steampowered.com/x")

    assert sleeps
    assert sleeps[0] <= steam_api._RATE_LIMIT_DELAY_CAP


def test_api_get_429_without_retry_after_uses_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """429 без заголовка Retry-After → дефолтная пауза, ретрай всё равно есть."""
    calls = {"n": 0}

    def fake_urlopen(*_a: object, **_k: object) -> _JsonResp:
        calls["n"] += 1
        if calls["n"] == 1:
            raise _http_error_429(retry_after=None)
        return _JsonResp({"ok": True})

    sleeps: list[float] = []
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr("time.sleep", lambda s: sleeps.append(s))

    result = steam_api._api_get("https://api.steampowered.com/x")

    assert result == {"ok": True}
    assert sleeps == [steam_api._RATE_LIMIT_DELAY]


# ── C2b: ретрай на транзиентный сетевой сбой (SSL/обрыв соединения) ────────
# Живая находка 2026-07-19: одиночный SSL EOF на любой из ~5 страниц
# GetAppList ронял всю пагинацию каталога вишлиста без единого повтора —
# _api_get ретраил только HTTP 429, не транспортные сбои.


def test_api_get_retries_on_transient_network_error_then_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = {"n": 0}

    def fake_urlopen(*_a: object, **_k: object) -> _JsonResp:
        calls["n"] += 1
        if calls["n"] == 1:
            raise urllib.error.URLError("EOF occurred in violation of protocol")
        return _JsonResp({"ok": True})

    sleeps: list[float] = []
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr("time.sleep", lambda s: sleeps.append(s))

    result = steam_api._api_get("https://api.steampowered.com/x")

    assert result == {"ok": True}
    assert calls["n"] == 2  # первый сбой, второй успех
    assert sleeps == [steam_api._NETWORK_RETRY_DELAY]


def test_api_get_network_error_bounded_retry_then_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Постоянный сетевой сбой → ограниченное число попыток, затем ошибка."""
    calls = {"n": 0}

    def fake_urlopen(*_a: object, **_k: object) -> _JsonResp:
        calls["n"] += 1
        raise urllib.error.URLError("connection reset")

    sleeps: list[float] = []
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr("time.sleep", lambda s: sleeps.append(s))

    with pytest.raises(RuntimeError):
        steam_api._api_get("https://api.steampowered.com/x")

    assert calls["n"] == steam_api._RATE_LIMIT_ATTEMPTS
    assert len(sleeps) == steam_api._RATE_LIMIT_ATTEMPTS - 1


def test_api_get_retries_on_remote_disconnected_then_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OSError-сбои (RemoteDisconnected и т.п.) тоже ретраятся, не только URLError."""
    calls = {"n": 0}

    def fake_urlopen(*_a: object, **_k: object) -> _JsonResp:
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionResetError("reset")
        return _JsonResp({"ok": True})

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr("time.sleep", lambda s: None)

    result = steam_api._api_get("https://api.steampowered.com/x")

    assert result == {"ok": True}
    assert calls["n"] == 2


def test_api_get_non_429_http_error_not_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Не-429 HTTP-код — это ответ сервера, не транспортный сбой: без ретрая."""
    calls = {"n": 0}

    def fake_urlopen(*_a: object, **_k: object) -> _JsonResp:
        calls["n"] += 1
        raise urllib.error.HTTPError(
            "https://api.steampowered.com/x",
            500,
            "Internal Server Error",
            email.message.Message(),
            None,
        )

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr("time.sleep", lambda s: None)

    with pytest.raises(RuntimeError):
        steam_api._api_get("https://api.steampowered.com/x")

    assert calls["n"] == 1  # без ретрая — сразу отдаём ошибку сервера


# ── C3: отсутствие response/games и game_count>0 при пустом games ───────────


def test_fetch_owned_games_missing_response_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(steam_api, "_api_get", lambda url: {})
    with pytest.raises(RuntimeError):
        steam_api.fetch_owned_games("key", _VALID_ID)


def test_fetch_owned_games_missing_games_key_returns_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        steam_api, "_api_get", lambda url: {"response": {"game_count": 0}}
    )
    assert steam_api.fetch_owned_games("key", _VALID_ID) == []


# B-6: game_count>0 при пустом games — битый/частичный ответ. Раньше это был
# тот же [], что и «у аккаунта нет игр», и вызывающий не мог их различить:
# verify_state.py видел owned=∅ и объявлял ВСЕ added.txt потерянными. Теперь
# — несколько повторов, и если ответ не исправился, RuntimeError (все
# вызывающие уже обрабатывают его как «источник недоступен»).


def test_fetch_owned_games_count_positive_empty_games_raises(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls = {"n": 0}

    def fake_api_get(url: str) -> dict:
        calls["n"] += 1
        return {"response": {"game_count": 5, "games": []}}

    monkeypatch.setattr(steam_api, "_api_get", fake_api_get)
    monkeypatch.setattr(steam_api.time, "sleep", lambda *_a: None)

    with (
        caplog.at_level(logging.WARNING, logger="sam_automation"),
        pytest.raises(RuntimeError, match="game_count"),
    ):
        steam_api.fetch_owned_games("key", _VALID_ID)

    assert calls["n"] == 1 + steam_api._AMBIGUOUS_OWNED_RETRIES
    assert any("game_count" in r.getMessage() for r in caplog.records)


def test_fetch_owned_games_count_positive_empty_games_recovers_on_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = [
        {"response": {"game_count": 2, "games": []}},
        {
            "response": {
                "game_count": 2,
                "games": [{"appid": 10}, {"appid": 20}],
            }
        },
    ]
    monkeypatch.setattr(steam_api, "_api_get", lambda url: responses.pop(0))
    monkeypatch.setattr(steam_api.time, "sleep", lambda *_a: None)

    result = steam_api.fetch_owned_games("key", _VALID_ID)

    assert [g["appid"] for g in result] == [10, 20]


# ── ключ API не уходит в текст ошибок (аудит 21.10.2026, B-21 #3) ────────────


def _invalid_url(*_a: object, **_k: object) -> None:
    # Так urllib отвечает на пробел в адресе: URL целиком, с ключом, в тексте.
    import http.client

    raise http.client.InvalidURL(
        "URL can't contain control characters. "
        "'/ISteamUser/ResolveVanityURL/v1/?key=SECRET123&vanityurl=a b' "
        "(found at least ' ')"
    )


def test_invalid_url_error_hides_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("urllib.request.urlopen", _invalid_url)
    monkeypatch.setattr(steam_api.time, "sleep", lambda _s: None)
    with pytest.raises(RuntimeError) as exc:
        steam_api._api_get("https://x/?key=SECRET123&vanityurl=a b")
    assert "SECRET123" not in str(exc.value)
    # traceback с exc_info печатает и причину — в ней ключ тоже был
    assert exc.value.__cause__ is None
    assert exc.value.__suppress_context__


def test_invalid_url_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    def _once(*a: object, **k: object) -> None:
        calls.append(1)
        _invalid_url()

    monkeypatch.setattr("urllib.request.urlopen", _once)
    monkeypatch.setattr(steam_api.time, "sleep", lambda _s: None)
    with pytest.raises(RuntimeError):
        steam_api._api_get("https://x/?key=SECRET123")
    assert len(calls) == 1


def test_redact_key_masks_only_the_key() -> None:
    text = "GET /v1/?key=ABC123&steamid=7656 failed"
    assert steam_api.redact_key(text) == "GET /v1/?key=***&steamid=7656 failed"
