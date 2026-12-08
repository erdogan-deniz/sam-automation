"""Проверки перед массовыми операциями, без обращения к Steam."""

import base64
import json
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module

import pytest

from app import cache, id_file
from app.cookies import account_token
from app.inventory.http import SteamHttp
from app.wishlist import clean, clean_state, orchestrate, wishlist_api


@pytest.mark.parametrize(
    "script",
    [
        "add_demos",
        "add_free_content",
        "fill_wishlist",
        "clean_wishlist",
        "sell_inventory",
    ],
)
def test_cli_limits(script):
    parser = import_module("scripts.library." + script)._build_parser()
    assert parser.parse_args(["--limit", "0"]).limit == 0
    with pytest.raises(SystemExit):
        parser.parse_args(["--limit", "-1"])
    if script in ("fill_wishlist", "clean_wishlist", "sell_inventory"):
        for value in ("-1", "nan", "inf"):
            with pytest.raises(SystemExit):
                parser.parse_args(["--interval", value])


def cookie(owner, subject):
    payload = base64.urlsafe_b64encode(
        json.dumps({"sub": subject}).encode()
    ).decode()
    return {"steamLoginSecure": f"{owner}||header.{payload}.sig"}


def test_cookie_owner_and_subject_must_match():
    assert account_token(cookie("1", "1"), "1")
    for data in (
        None,
        {},
        cookie("2", "1"),
        cookie("1", "2"),
        {"steamLoginSecure": "1||bad"},
    ):
        assert account_token(data, "1") is None


@pytest.mark.parametrize(
    "module,action", [(clean, clean.remove), (orchestrate, orchestrate.add)]
)
def test_wrong_account_never_posts(monkeypatch, module, action):
    monkeypatch.setattr(
        module, "get_web_cookies", lambda *a, **k: cookie("2", "2")
    )
    monkeypatch.setattr(
        wishlist_api,
        "add_pending",
        lambda *a, **k: pytest.fail("unexpected POST"),
    )
    assert action(steam_id="1", candidates=[9]).auth_fail


def test_refresh_checks_new_account(monkeypatch):
    calls = []

    def get(*args, refresh=False, **kwargs):
        return cookie("2", "2") if refresh else cookie("1", "1")

    def post(*args, **kwargs):
        calls.append(1)
        return wishlist_api.AddResult(auth_fail=True)

    monkeypatch.setattr(orchestrate, "get_web_cookies", get)
    monkeypatch.setattr(wishlist_api, "add_pending", post)
    assert orchestrate.add(steam_id="1", candidates=[90000001]).auth_fail
    assert len(calls) == 1


def test_saved_candidates_require_same_owner(monkeypatch, tmp_path):
    path = tmp_path / "saved"
    monkeypatch.setattr(clean_state, "CANDIDATES_FILE", path)
    path.write_text("12\n")
    with pytest.raises(ValueError):
        clean_state.load_candidates(steam_id="1")
    clean_state.save_candidates([12], steam_id="1")
    assert clean_state.load_candidates(steam_id="1") == [12]
    with pytest.raises(ValueError):
        clean_state.load_candidates(steam_id="2")


@pytest.mark.parametrize(
    "status,code",
    [(503, None), (503, "1"), (503, "2"), (200, None), (200, "999")],
)
def test_unknown_response_stops_without_permanent_refusal(status, code):
    saved = []
    result = wishlist_api.add_pending(
        "token",
        [4, 5],
        call=lambda *_: wishlist_api._classify(status, code),
        persist=lambda a, o: saved.append((a, o)),
    )
    assert (
        result.error == [4] and not result.refused and saved == [(4, "error")]
    )


def test_cookie_is_scoped_and_not_forwarded():
    http = SteamHttp("1||token")
    for url in (
        "https://api.steampowered.com/",
        "https://steamcommunity.com.example/",
        "http://steamcommunity.com/",
    ):
        assert http._request(url).get_header("Cookie") is None
    req = http._request("https://steamcommunity.com/")
    assert req.get_header("Cookie") and "Cookie" not in req.headers


def test_transition_survives_interruption(monkeypatch, tmp_path):
    for name in (
        "DONE_IDS_FILE",
        "ERROR_IDS_FILE",
        "NO_ACHIEVEMENTS_FILE",
        "NOT_OWNED_FILE",
    ):
        monkeypatch.setattr(cache, name, tmp_path / name)
    cache.mark_no_achievements(7)
    cache.mark_error_id(7)
    assert not cache.load_no_achievements_ids()
    with monkeypatch.context() as m:
        m.setattr(
            id_file,
            "_atomic_write_text",
            lambda *a: (_ for _ in ()).throw(OSError("disk")),
        )
        with pytest.raises(OSError):
            cache.mark_done(7)
    assert cache.load_error_ids() == {7}
    cache.mark_done(7)
    assert cache.load_done_ids() == {7} and not cache.load_error_ids()


def test_parallel_updates_keep_all_ids(tmp_path):
    path = tmp_path / "ids"
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda i: id_file._append_id(path, i), range(1, 17)))
    assert id_file.load_ids_file(path) == set(range(1, 17))
