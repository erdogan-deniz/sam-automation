"""Вход по QR без сети, настоящих аккаунтов и записей в профиль."""

import base64
import json
from contextlib import nullcontext
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from app.auth import jwt
from app.steam import qr_login as qr
from app.steam import qr_window as window

SID = "76561198000000001"
URL = "https://s.team/q/1/test"


def token(sid=SID, aud="client"):
    payload = json.dumps({"sub": sid, "aud": [aud]}).encode()
    return "test." + base64.urlsafe_b64encode(payload).decode() + ".unused"


def reply(code=1, **fields):
    body = dict(
        new_client_id=0,
        new_challenge_url="",
        account_name="",
        refresh_token="",
        access_token="",
    )
    return NS(header=NS(eresult=code), body=NS(**(body | fields)))


@pytest.fixture
def flow(tmp_path, monkeypatch):
    start, check = Mock(), Mock()
    start.anonymous_login.return_value = 1
    begin = reply(challenge_url=URL, client_id=1, request_id=b"id", interval=1)
    start.send_um_and_wait.side_effect = [
        begin,
        reply(new_client_id=2, new_challenge_url=URL + "2"),
        reply(account_name="player", refresh_token=token()),
    ]
    check.steam_id = SID
    check.once.side_effect = lambda _, cb: cb(None)
    cache = tmp_path / "client"
    cache.write_bytes(b"old")
    monkeypatch.setattr(qr, "_USERNAME_FILE", tmp_path / "user")
    monkeypatch.setattr(qr, "_JWT_REFRESH_CLIENT_FILE", cache)
    monkeypatch.setattr(jwt, "_CRED_DIR", tmp_path)
    monkeypatch.setattr(qr, "SteamClient", Mock(side_effect=[start, check]))
    monkeypatch.setattr(qr, "fix_packet_reader", lambda _: None)
    monkeypatch.setattr(qr, "_cm_login_with_jwt", Mock(return_value=1))
    monkeypatch.setattr(qr, "library_lock", lambda _: nullcontext())
    frames = []
    monkeypatch.setattr(window, "run_window", lambda fn: fn(frames.append))
    return NS(start=start, check=check, cache=cache, frames=frames, begin=begin)


def test_rotating_qr_verifies_before_encrypted_save(flow, caplog):
    qr.login_qr(SID)
    assert flow.frames == [URL, URL + "2", None]
    assert flow.start.send_um_and_wait.call_args.args[1] == {
        "client_id": 2,
        "request_id": b"id",
    }
    qr._cm_login_with_jwt.assert_called_once_with(
        flow.check, "player", token(), 30, forget_invalid=False
    )
    flow.start.disconnect.assert_called_once()
    flow.check.disconnect.assert_called_once()
    assert jwt._load_cached_login(flow.cache) == ("player", token())
    assert token().encode() not in flow.cache.read_bytes()
    assert not qr._USERNAME_FILE.exists()
    assert URL not in caplog.text and token() not in caplog.text


@pytest.mark.parametrize(
    "failure",
    [
        "wrong_token",
        "web",
        "malformed",
        "wrong_cm",
        "refused",
        "no_licenses",
        "saved_user",
        "no_name",
        "poll",
        "begin",
        "foreign_url",
        "rotated_url",
    ],
)
def test_failure_preserves_cache(flow, monkeypatch, failure):
    if failure in ("wrong_token", "web", "malformed", "no_name"):
        value = {
            "wrong_token": token("other"),
            "web": token(aud="web"),
            "malformed": "bad",
            "no_name": token(),
        }[failure]
        flow.start.send_um_and_wait.side_effect = [
            flow.begin,
            reply(
                account_name="" if failure == "no_name" else "player",
                refresh_token=value,
            ),
        ]
    elif failure == "wrong_cm":
        flow.check.steam_id = "other"
    elif failure == "refused":
        qr._cm_login_with_jwt.return_value = 15
    elif failure == "no_licenses":
        monkeypatch.setattr(
            qr, "Event", lambda: Mock(wait=lambda timeout: False)
        )
    elif failure == "saved_user":
        qr._USERNAME_FILE.write_text("someone_else")
    elif failure == "poll":
        flow.start.send_um_and_wait.side_effect = [flow.begin, reply(9)]
    elif failure == "begin":
        flow.start.send_um_and_wait.side_effect = [reply(87)]
    elif failure == "foreign_url":
        flow.begin.body.challenge_url = "https://s.team@example.org/q/1/test"
    elif failure == "rotated_url":
        flow.start.send_um_and_wait.side_effect = [
            flow.begin,
            reply(new_challenge_url="http://s.team/q/1/test"),
        ]
    with pytest.raises(qr.LoginError):
        qr.login_qr(SID)
    assert flow.cache.read_bytes() == b"old"
    flow.start.disconnect.assert_called_once()
    if failure in ("wrong_cm", "refused", "no_licenses"):
        flow.check.disconnect.assert_called_once()
    else:
        qr._cm_login_with_jwt.assert_not_called()


def test_window_cancel_during_network_wait(monkeypatch):
    root = Mock()
    monkeypatch.setattr(window.tk, "Tk", lambda: root)
    for widget in ("Label", "Canvas", "Button"):
        monkeypatch.setattr(window.tk, widget, Mock())
    closed = []

    def wait(display):
        try:
            window.gevent.sleep(5)
        finally:
            closed.append(True)

    def cancel():
        if root.update.call_count == 2:
            root.protocol.call_args.args[1]()

    root.update.side_effect = cancel
    with pytest.raises(qr.LoginError, match="отменён"):
        window.run_window(wait)
    assert closed
    root.destroy.assert_called_once()


def test_draw_replaces_previous_code():
    canvas = Mock()
    window._draw(canvas, URL)
    canvas.delete.assert_called_once_with("all")
    assert canvas.create_rectangle.call_count > 100
