import io
import logging
import urllib.error
import urllib.request
from email.utils import formatdate
from unittest.mock import patch

import pytest

from app.config import Config
from app.steam import http_read, steam_api, store_search
from app.validator import validate


def error(code, delay=None):
    return urllib.error.HTTPError(
        "https://example.org",
        code,
        "unavailable",
        {"Retry-After": delay} if delay else {},
        None,
    )


@pytest.mark.parametrize("code", [500, 502, 503, 504])
def test_api_recovers_from_server_error(code):
    with (
        patch(
            "urllib.request.urlopen",
            side_effect=[error(code), io.BytesIO(b'{"ok":true}')],
        ),
        patch("time.sleep") as sleep,
    ):
        assert steam_api._api_get("https://example.org") == {"ok": True}
        sleep.assert_called_once_with(15)


def test_store_waits_and_retries_same_page():
    with (
        patch(
            "urllib.request.urlopen",
            side_effect=[
                error(429),
                error(429),
                io.BytesIO(b'{"results_html":"","total_count":0}'),
            ],
        ) as op,
        patch("time.sleep") as sleep,
    ):
        assert store_search.search_page(
            category1=10, start=700, count=100, maxprice_free=False
        ) == ([], 0)
        assert [c.args[0] for c in sleep.call_args_list] == [60, 120]
        assert all("start=700" in c.args[0].full_url for c in op.call_args_list)


def test_retry_after_http_date():
    with patch("time.time", return_value=1000):
        assert (
            http_read.retry_after(error(503, formatdate(1100, usegmt=True)))
            == 100
        )


def test_never_replays_post():
    req = urllib.request.Request("https://example.org", data=b"x")
    with patch("urllib.request.urlopen") as op, pytest.raises(ValueError):
        http_read.read_get(req)
    op.assert_not_called()


def test_validation_outage_is_not_config_error(caplog):
    cfg = Config(steam_api_key="fake", steam_id="123")
    with (
        patch("urllib.request.urlopen", side_effect=error(502)) as op,
        patch("time.sleep") as sleep,
        caplog.at_level(logging.ERROR),
        pytest.raises(SystemExit),
    ):
        validate(cfg)
    assert op.call_count == 4
    assert [c.args[0] for c in sleep.call_args_list] == [30, 90, 180]
    assert "HTTP 502" in caplog.text and "Fix config.yaml" not in caplog.text


def test_validation_recovers_and_checks_account():
    cfg = Config(steam_api_key="fake", steam_id="123")
    with (
        patch(
            "urllib.request.urlopen",
            side_effect=[
                error(502),
                io.BytesIO(b'{"response":{"players":[{"steamid":"123"}]}}'),
            ],
        ),
        patch("time.sleep"),
    ):
        validate(cfg)
    with (
        patch(
            "urllib.request.urlopen",
            return_value=io.BytesIO(
                b'{"response":{"players":[{"steamid":"999"}]}}'
            ),
        ),
        pytest.raises(SystemExit),
    ):
        validate(cfg)


def test_last_retry_after_stops_outer_retries():
    with (
        patch("urllib.request.urlopen", side_effect=error(503, "90")),
        patch("time.sleep") as sleep,
        pytest.raises(http_read.RetryLater),
    ):
        steam_api._api_get("https://example.org")
    assert [c.args[0] for c in sleep.call_args_list] == [90, 90]


def test_wrong_account_and_bad_request_do_not_wait():
    with (
        patch("urllib.request.urlopen", side_effect=error(403)) as op,
        patch("time.sleep") as sleep,
        pytest.raises(RuntimeError),
    ):
        steam_api._api_get("https://example.org")
    assert op.call_count == 1
    sleep.assert_not_called()
