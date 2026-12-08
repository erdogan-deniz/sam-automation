from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.auth.iauth_service import _poll_tokens, _submit_guard_code


def response(access="", refresh="", new_id=0, result=1):
    return SimpleNamespace(
        header=SimpleNamespace(eresult=result),
        body=SimpleNamespace(
            access_token=access, refresh_token=refresh, new_client_id=new_id
        ),
    )


@pytest.mark.parametrize(
    ("cm", "access", "refresh", "expected"),
    [
        (True, "", "client-token", ("", "client-token")),
        (True, "web-only", "", None),
        (False, "", "client-only", None),
        (False, "web-token", "", ("web-token", "")),
    ],
)
def test_requires_token_for_requested_session(cm, access, refresh, expected):
    client = Mock()
    client.send_um_and_wait.return_value = response(access, refresh)
    assert (
        _poll_tokens(client, 1, b"request", 1, 1, for_steam_client=cm)
        == expected
    )


def test_poll_tracks_new_client_and_preserves_request():
    client = Mock()
    client.send_um_and_wait.side_effect = [
        None,
        response(new_id=42),
        response(refresh="valid"),
    ]
    assert _poll_tokens(client, 1, b"request", 1, 3, for_steam_client=True) == (
        "",
        "valid",
    )
    assert client.send_um_and_wait.call_args.args[1] == {
        "client_id": 42,
        "request_id": b"request",
    }


def test_rejection_is_terminal_and_tokens_are_not_logged(caplog):
    client = Mock()
    client.send_um_and_wait.return_value = response(
        refresh="private-value", result=5
    )
    assert (
        _poll_tokens(client, 1, b"request", 1, 3, for_steam_client=True) is None
    )
    client.send_um_and_wait.assert_called_once()
    assert "private-value" not in caplog.text


def test_missing_session_explains_failure_and_stops(caplog):
    client = Mock()
    client.send_um_and_wait.return_value = response(result=9)
    assert (
        _poll_tokens(client, 1, b"request", 1, 3, for_steam_client=True) is None
    )
    client.send_um_and_wait.assert_called_once()
    assert "Steam не нашёл сессию входа (9)" in caplog.text


@pytest.mark.parametrize(
    ("result", "poll"),
    [
        (1, True),
        (29, True),
        (84, False),
        (87, False),
        (9, False),
        (None, False),
    ],
)
def test_guard_does_not_prompt_again(monkeypatch, result, poll):
    client = Mock()
    client.send_um_and_wait.return_value = (
        response(result=result) if result else None
    )
    monkeypatch.setattr(
        "builtins.input", lambda _: pytest.fail("unexpected prompt")
    )
    assert _submit_guard_code(client, 1, 2, 3, "first", "prompt") is poll
    client.send_um_and_wait.assert_called_once()


@pytest.mark.parametrize("result", [65, 71, 88])
def test_guard_retries_only_code_errors(monkeypatch, result):
    client = Mock()
    client.send_um_and_wait.side_effect = [response(result=result), response()]
    monkeypatch.setattr("builtins.input", lambda _: "second")
    assert _submit_guard_code(client, 1, 2, 3, "first", "prompt")
    assert client.send_um_and_wait.call_args.args[1]["code"] == "second"
