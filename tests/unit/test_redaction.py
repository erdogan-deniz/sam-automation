import logging
from io import StringIO
from unittest.mock import patch
from urllib.parse import parse_qs

import pytest

from app.config import Config
from app.notify import send_telegram
from app.redaction import RedactRecord, redact, register_secrets


@pytest.mark.parametrize(
    "text",
    [
        "?key=SECRET&appid=10",
        "steamLoginSecure=SECRET; sessionid=SECRET",
        "{'password': 'a SECRET value'}",
        ' "refresh_token": "SECRET"',
        "Authorization: Bearer SECRET",
        "Cookie: other=SECRET",
        "/bot123:SECRET/sendMessage",
        "/bot123%3ASECRET/sendMessage",
        "eyJabc.SECRET.signature",
        "access_token%3DSECRET",
    ],
)
def test_sensitive_text(text):
    assert "SECRET" not in redact(text)
    assert "appid=10" in redact("?key=SECRET&appid=10")


def test_traceback_and_interpolated_values_are_filtered():
    register_secrets("configured_SECRET")
    stream = StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(RedactRecord())
    logger = logging.Logger("test")
    logger.addHandler(handler)
    try:
        raise RuntimeError("refresh_token=SECRET")
    except RuntimeError:
        logger.exception("failed %s", "configured_SECRET")
    assert "RuntimeError" in stream.getvalue()
    assert "SECRET" not in stream.getvalue()


def test_telegram_payload_redacted_but_destination_unchanged():
    cfg = Config(telegram_bot_token="123:SECRET", telegram_chat_id="42")
    with patch("app.notify.urllib.request.urlopen") as send:
        send_telegram("123:SECRET key=SECRET", cfg)
    request = send.call_args.args[0]
    assert "123:SECRET" in request.full_url
    assert "SECRET" not in parse_qs(request.data.decode())["text"][0]
