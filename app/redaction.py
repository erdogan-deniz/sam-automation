"""Скрытие учётных данных перед выводом диагностики."""

from __future__ import annotations

import logging
import re

_MASK = "<hidden>"
_configured: set[str] = set()
_FIELD = re.compile(
    r"""(?ix)(\b(?:steam_api_key|telegram_bot_token|steamLoginSecure|steamRememberLogin|sessionid|access_token|refresh_token|password|shared_secret|identity_secret|key)\b["']?\s*(?:[:=]|%3d)\s*)"""
    r"""(?:"[^"\r\n]*"|'[^'\r\n]*'|[^&;,\s"'<>]+)"""
)
_AUTH = re.compile(
    r"(?im)(\b(?:authorization|cookie|set-cookie)\s*:\s*)[^\r\n]+"
)
_TOKEN = re.compile(
    r"(?i)\beyJ[\w-]+\.[\w-]+\.[\w-]+|(?<=/bot)\d+(?::|%3a)[\w-]+"
)


def register_secrets(*values: str) -> None:
    _configured.update(v for v in values if len(v) >= 8)


def redact(text: str) -> str:
    text = _AUTH.sub(lambda m: m[1] + _MASK, text)
    text = _FIELD.sub(lambda m: m[1] + _MASK, text)
    for value in tuple(_configured):
        text = text.replace(value, _MASK)
    return _TOKEN.sub(_MASK, text)


class RedactRecord(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # Очищаем и запись для родительских обработчиков, включая traceback.
        record.msg = redact(record.getMessage())
        record.args = ()
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(
                record.exc_info
            )
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        if record.stack_info:
            record.stack_info = redact(record.stack_info)
        return True
