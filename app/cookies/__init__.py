"""Получение JWT-кук Steam Community.

Субмодули:
  storage     — manual_cookie.txt, remember_login.txt, jwt_expired()
  web_refresh — обновление через steamRememberLogin
  playwright  — Playwright visible login (одноразовый вход)

Публичный API: get_web_cookies(username, *, interactive=True)
"""

from __future__ import annotations

import base64
import json
import logging
import os

from app.auth.jwt import _jwt_from_refresh_token

from .playwright import _playwright_login
from .storage import _load_manual_cookie, _save_manual_cookie
from .web_refresh import _web_refresh

log = logging.getLogger("sam_automation")


def get_web_cookies(
    username: str, *, interactive: bool = True, refresh: bool = False
) -> dict | None:
    """Возвращает JWT-куки веб-сессии Steam Community.

    Порядок попыток (все автоматические, без ввода данных):
      1. Сохранённый access token (~24ч)
      2. steamRememberLogin — web-обновление без перелогина (месяцы)
      3. JWT refresh token через CM — обновление без 2FA (месяцы)
      4. Браузер (один раз, потом пп. 1-3 работают автоматически)
    """
    # 1. Действующий сохранённый token
    cookies = None if refresh else _load_manual_cookie()
    if cookies:
        return cookies

    # 2. Обновление через steamRememberLogin (web, без CM)
    cookies = _web_refresh()
    if cookies:
        return cookies

    # 3. Обновление через JWT refresh token (CM протокол)
    cookies = _jwt_from_refresh_token()
    if cookies:
        _save_manual_cookie(cookies["steamLoginSecure"])
        return cookies

    if not interactive or os.environ.get("SAM_UNATTENDED") == "1":
        log.info(
            "Нет сохранённого cookie. Запусти скрипт интерактивно для входа."
        )
        return None

    # 4. Первичный вход через браузер (один раз)
    cookies = _playwright_login()
    if cookies:
        return cookies

    return None


def account_token(cookies: dict | None, steam_id: str) -> str | None:
    """Сверяем ID в cookie и в самом токене. Подпись проверяет Steam."""
    value = (cookies or {}).get("steamLoginSecure")
    if not isinstance(value, str) or not steam_id or not steam_id.isdecimal():
        return None
    owner, _, token = value.partition("||")
    try:
        header, payload, signature = token.split(".")
        claims = json.loads(
            base64.b64decode(
                payload + "=" * (-len(payload) % 4),
                altchars=b"-_",
                validate=True,
            )
        )
    except (ValueError, UnicodeError):
        return None
    if (
        header
        and signature
        and owner == steam_id
        and isinstance(claims, dict)
        and str(claims.get("sub")) == steam_id
    ):
        return token
    log.error(
        "Аккаунт веб-сессии Steam не совпадает с настройками или токен повреждён"
    )
    return None
