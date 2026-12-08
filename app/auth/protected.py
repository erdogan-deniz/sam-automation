"""Локальный кэш Steam под Windows DPAPI в контексте текущего пользователя."""

from __future__ import annotations

import base64
from pathlib import Path

import win32crypt

from app.id_file import _atomic_write_text, _locked

_PREFIX = "SAM-DPAPI:1:"
_NO_UI = 1  # CRYPTPROTECT_UI_FORBIDDEN, без CRYPTPROTECT_LOCAL_MACHINE


class ProtectionError(RuntimeError):
    """Ошибка без содержимого секрета или текста исключения криптопровайдера."""


def _decrypt(path: Path, text: str) -> str:
    try:
        if not text.startswith(_PREFIX):
            raise ValueError
        blob = base64.b64decode(text[len(_PREFIX) :], validate=True)
        _, raw = win32crypt.CryptUnprotectData(
            blob, path.name.encode(), None, None, _NO_UI
        )
        return raw.decode("utf-8")
    except Exception:
        raise ProtectionError(
            f"Не удалось открыть {path.name} под текущим пользователем Windows"
        ) from None


def _save(path: Path, value: str) -> None:
    try:
        blob = win32crypt.CryptProtectData(
            value.encode(),
            "SAM Automation",
            path.name.encode(),
            None,
            None,
            _NO_UI,
        )
        text = _PREFIX + base64.b64encode(blob).decode("ascii")
        if _decrypt(path, text) != value:
            raise ValueError
    except Exception:
        raise ProtectionError(
            f"Не удалось защитить {path.name}. Исходный файл сохранён"
        ) from None
    _atomic_write_text(path, text)


def save_secret(path: Path, value: str) -> None:
    with _locked(path.parent):
        _save(path, value)


def load_secret(path: Path) -> str:
    """Переводим прежний текст в DPAPI при первом чтении под блокировкой."""
    with _locked(path.parent):
        text = path.read_bytes().decode("utf-8")
        if text.startswith("SAM-DPAPI"):
            return _decrypt(path, text)
        _save(path, text)
        return text
