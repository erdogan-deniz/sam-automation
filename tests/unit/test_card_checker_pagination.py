"""Проверка полноты списка карточек и обработки ошибок Steam."""

from __future__ import annotations

import re

import pytest

from app.cards import card_checker


def _page_with_game(appid: int, drops: int, filler: str = "") -> str:
    """Минимальный HTML badge_row с одной игрой с дропами."""
    return (
        f'<div class="badge_row">{filler}'
        '<div class="badge_title_stats_drops">'
        f'<span class="progress_info_bold">{drops} card drops remaining</span>'
        '<div class="card_drop_info_dialog" '
        f'id="card_drop_info_gamebadge_{appid}_1_0"></div>'
        "</div></div>"
    )


_PAGE_END = '<div id="responsive_page_template_content">no badges</div>'


def _page_num(url: str) -> int:
    m = re.search(r"[?&]p=(\d+)", url)
    return int(m.group(1)) if m else 1


def _install(monkeypatch, pages, fail_counts) -> dict[int, int]:
    """Мок _fetch_page: pages[p] -> html; fail_counts[p] раз кидает RuntimeError.

    Возвращает счётчик вызовов по номеру страницы.
    """
    remaining_fails = dict(fail_counts)
    calls: dict[int, int] = {}

    def fake_fetch(opener, url):
        p = _page_num(url)
        calls[p] = calls.get(p, 0) + 1
        if remaining_fails.get(p, 0) > 0:
            remaining_fails[p] -= 1
            raise RuntimeError(f"SSL boom page {p}")
        return pages.get(p, _PAGE_END)

    monkeypatch.setattr(card_checker, "_make_opener", lambda cookies: object())
    monkeypatch.setattr(card_checker, "_fetch_page", fake_fetch)
    monkeypatch.setattr(card_checker.time, "sleep", lambda *_: None)
    return calls


SID = "76561190000000000"


def _wrap(body, page=1, last=1):
    nav = f'<span class="page_current">{page}</span>' if last > 1 else ""
    if page < last:
        nav += (
            f'<a class="pagelink" href="?l=english&amp;p={page + 1}">next</a>'
        )
    return f'<html><script>var g_steamID = "{SID}"</script><div class="profile_badges_header"></div>{nav}{body}</html>'


def test_complete_after_retry(monkeypatch):
    pages = {
        n: _wrap(_page_with_game(g, d), n, 3)
        for n, (g, d) in enumerate([(111, 3), (222, 2), (111, 3)], 1)
    }
    calls = _install(monkeypatch, pages, {2: 1})
    assert card_checker.fetch_games_with_card_drops({}, SID) == [
        (222, 2),
        (111, 3),
    ]
    assert calls == {1: 1, 2: 2, 3: 1}


def test_no_drops_confirmed(monkeypatch):
    body = _page_with_game(1, 0).replace("0 card drops", "No card drops")
    body += '<div class="badge_row"><div class="badge_title_stats_drops"></div></div>'
    _install(monkeypatch, {1: _wrap(body)}, {})
    assert card_checker.fetch_games_with_card_drops({}, SID) == []


@pytest.mark.parametrize(
    "html",
    ["<html>Login</html>", _wrap(_page_with_game(1, 0)).replace(SID, "123")],
)
def test_wrong_session(monkeypatch, html):
    _install(monkeypatch, {1: html}, {})
    with pytest.raises(card_checker.AuthError):
        card_checker.fetch_games_with_card_drops({}, SID)


@pytest.mark.parametrize(
    "html",
    [
        _wrap("profile_private"),
        _wrap(""),
        _wrap(_page_with_game(1, 1))[:-7],
        _wrap(_page_with_game(1, 1).replace("gamebadge_1", "unknown")),
        _wrap(_page_with_game(0, 1)),
        _wrap(_page_with_game(1, 1).replace("1 card drops", "unknown")),
        _wrap(
            _page_with_game(1, 0)
            + _page_with_game(2, 1).replace("progress_info_bold", "changed")
        ),
        _wrap('<div class="badge_row"></div>'),
        _wrap(_page_with_game(1, 1), 1, 3).replace("p=2", "p=3"),
    ],
)
def test_unknown_is_not_success(monkeypatch, html):
    _install(monkeypatch, {1: html}, {})
    with pytest.raises(RuntimeError):
        card_checker.fetch_games_with_card_drops({}, SID)


@pytest.mark.parametrize("failure", ["repeat", "network", "cap", "login"])
def test_no_partial_results(monkeypatch, failure):
    first = _wrap(_page_with_game(1, 1), 1, 2)
    if failure == "cap":
        monkeypatch.setattr(card_checker, "_MAX_BADGE_PAGES", 1)
    calls = _install(
        monkeypatch,
        {1: first, 2: "login" if failure == "login" else first},
        {2: 99} if failure == "network" else {},
    )
    with pytest.raises(
        card_checker.AuthError if failure == "login" else RuntimeError
    ):
        card_checker.fetch_games_with_card_drops({}, SID)
    assert (
        calls.get(2, 0)
        == {
            "repeat": 1,
            "login": 1,
            "network": card_checker._PAGE_RETRIES,
            "cap": 0,
        }[failure]
    )


def test_unverified_game_page_is_unknown(monkeypatch):
    _install(
        monkeypatch,
        {1: '<span class="progress_info_bold">No card drops remaining</span>'},
        {},
    )
    assert card_checker.check_cards_remaining({}, SID, 1) == -1


def _gamecards_html(drops: int) -> str:
    return _wrap(
        f'<span class="progress_info_bold">{drops} card drops remaining</span>'
    )


def test_check_cards_remaining_retries_transient(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Одиночный SSL-блип в перечитке не даёт -1 — читается с ретраем."""
    calls = {"n": 0}

    def fake_fetch(opener: object, url: str) -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("SSL boom")
        return _gamecards_html(2)

    monkeypatch.setattr(card_checker, "_make_opener", lambda cookies: object())
    monkeypatch.setattr(card_checker, "_fetch_page", fake_fetch)
    monkeypatch.setattr(card_checker.time, "sleep", lambda *_: None)

    result = card_checker.check_cards_remaining({}, "76561190000000000", 774241)

    assert result == 2  # не -1: транзиентный отказ пережит ретраем


def test_fetch_page_wraps_remote_disconnected() -> None:
    """RemoteDisconnected (редирект) → RuntimeError, чтобы ретрай его поймал.

    Реальный краш A/B-прогона: при 302 на страницу логина getresponse кидал
    http.client.RemoteDisconnected — подкласс OSError, но НЕ urllib URLError →
    проходил мимо except и рушил весь прогон вместо штатного ретрая.
    """
    import http.client

    class _BoomOpener:
        def open(self, url: str, timeout: int = 15) -> object:
            raise http.client.RemoteDisconnected(
                "Remote end closed connection without response"
            )

    with pytest.raises(RuntimeError):
        card_checker._fetch_page(
            _BoomOpener(), f"{card_checker._COMMUNITY_BASE}/x"
        )


def test_fetch_page_wraps_os_error() -> None:
    """Любой OSError (сброс соединения / SSL-таймаут) тоже → RuntimeError."""

    class _BoomOpener:
        def open(self, url: str, timeout: int = 15) -> object:
            raise ConnectionResetError("connection reset by peer")

    with pytest.raises(RuntimeError):
        card_checker._fetch_page(
            _BoomOpener(), f"{card_checker._COMMUNITY_BASE}/x"
        )


def _http_error_opener(code: int, retry_after: str | None = None) -> object:
    """Opener, чей .open() кидает urllib HTTPError с заданным кодом."""
    import email.message
    import urllib.error

    hdrs = email.message.Message()
    if retry_after is not None:
        hdrs["Retry-After"] = retry_after

    class _Boom:
        def open(self, url: str, timeout: int = 15) -> object:
            raise urllib.error.HTTPError(url, code, "boom", hdrs, None)

    return _Boom()


def test_fetch_page_429_is_rate_limit_with_retry_after() -> None:
    """429 → _RateLimitError с распарсенным Retry-After (умный бэкофф)."""
    with pytest.raises(card_checker._RateLimitError) as exc:
        card_checker._fetch_page(
            _http_error_opener(429, "7"), f"{card_checker._COMMUNITY_BASE}/x"
        )
    assert exc.value.retry_after == 7.0


def test_fetch_page_403_is_auth_error() -> None:
    """403 (истёкшие куки / нет доступа) → AuthError, а не транзиент."""
    with pytest.raises(card_checker.AuthError):
        card_checker._fetch_page(
            _http_error_opener(403), f"{card_checker._COMMUNITY_BASE}/x"
        )


def test_retry_does_not_retry_auth_error() -> None:
    """AuthError НЕ ретраится (куки ретраем не чинятся) — ровно 1 попытка."""
    import urllib.error

    calls = {"n": 0}

    class _Boom:
        def open(self, url: str, timeout: int = 15) -> object:
            calls["n"] += 1
            raise urllib.error.HTTPError(url, 403, "Forbidden", None, None)

    with pytest.raises(card_checker.AuthError):
        card_checker._fetch_page_with_retry(
            _Boom(), f"{card_checker._COMMUNITY_BASE}/x"
        )
    assert calls["n"] == 1


def test_retry_honors_rate_limit_then_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """429 ретраится с бэкоффом по Retry-After, затем страница читается."""
    import email.message
    import urllib.error

    slept: list[float] = []
    monkeypatch.setattr(card_checker.time, "sleep", lambda s: slept.append(s))
    hdrs = email.message.Message()
    hdrs["Retry-After"] = "3"
    calls = {"n": 0}

    class _Resp:
        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *_: object) -> bool:
            return False

        def read(self) -> bytes:
            return b"<html>ok</html>"

    class _Flaky:
        def open(self, url: str, timeout: int = 15) -> object:
            calls["n"] += 1
            if calls["n"] == 1:
                raise urllib.error.HTTPError(url, 429, "rate", hdrs, None)
            return _Resp()

    result = card_checker._fetch_page_with_retry(
        _Flaky(), f"{card_checker._COMMUNITY_BASE}/x"
    )
    assert "ok" in result
    assert 3.0 in slept


def test_cookies_are_scoped_to_https_community():
    import urllib.request

    opener = card_checker._make_opener({"sessionid": "example"})
    for url, expected in [
        ("https://steamcommunity.com/", True),
        ("https://example.org/", False),
        ("http://steamcommunity.com/", False),
    ]:
        req = urllib.request.Request(url)
        for handler in opener.process_request[req.type]:
            req = getattr(handler, req.type + "_request")(req)
        assert req.has_header("Cookie") == expected
