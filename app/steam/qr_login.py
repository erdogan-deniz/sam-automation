"""Однократный вход Steam CM по QR. До проверки аккаунта кэш не меняется."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import gevent
from gevent.event import Event
from steam.client import SteamClient
from steam.enums import EResult
from steam.enums.emsg import EMsg

from app.auth._constants import _JWT_REFRESH_CLIENT_FILE, _USERNAME_FILE
from app.auth.iauth_service import _poll_tokens
from app.auth.jwt import _cm_login_with_jwt, _save_jwt_refresh
from app.auth.protocol import register_auth_messages
from app.run_lock import library_lock

from .packet_reader import fix_packet_reader


class LoginError(Exception):
    """Сообщение для пользователя без URL, токенов и данных аккаунта."""


def _check_token(token: str, expected: str) -> None:
    # Предварительная проверка. Подлинность и владельца подтверждает сам CM.
    try:
        _, payload, _ = token.split(".")
        claims = json.loads(base64.urlsafe_b64decode(payload + "==="))
        audience = claims.get("aud")
        ok = str(claims.get("sub")) == expected and (
            audience == "client"
            or isinstance(audience, list)
            and "client" in audience
        )
    except (ValueError, AttributeError):
        ok = False
    if not ok:
        raise LoginError(
            "Токен не соответствует аккаунту или типу входа Steam CM."
        )


def _request(show: Callable[[str], None]) -> tuple[str, str]:
    register_auth_messages()
    client = SteamClient()
    name = ""

    def challenge(url: str) -> None:
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or parsed.netloc != "s.team"
            or not parsed.path.startswith("/q/")
            or len(url) > 512
        ):
            raise LoginError(
                "Steam вернул неожиданный адрес QR. Вход остановлен."
            )
        show(url)

    def update(body: Any) -> None:
        nonlocal name
        if body.new_challenge_url:
            challenge(body.new_challenge_url)
        if body.account_name:
            name = body.account_name.strip()

    try:
        fix_packet_reader(client.connection)
        with gevent.Timeout(
            30, LoginError("Истекло время подключения к Steam.")
        ):
            if not client.connect() or client.anonymous_login() != EResult.OK:
                raise LoginError("Не удалось подключиться к Steam.")
        details = {"device_friendly_name": "SAM Automation", "platform_type": 1}
        reply = client.send_um_and_wait(
            "Authentication.BeginAuthSessionViaQR#1",
            {**details, "device_details": {**details, "os_type": 16}},
            timeout=20,
        )
        if reply is None:
            raise LoginError("Steam не ответил на запрос QR.")
        if reply.header.eresult != EResult.OK:
            raise LoginError(
                f"Steam отклонил запрос QR (код {int(reply.header.eresult)})."
            )
        begin = reply.body
        challenge(begin.challenge_url)
        tokens = _poll_tokens(
            client,
            begin.client_id,
            begin.request_id,
            max(1, begin.interval),
            75,
            for_steam_client=True,
            on_update=update,
        )
        if not tokens or not name:
            raise LoginError(
                "Steam не выдал полные данные входа. Попробуйте позже."
            )
        return name, tokens[1]
    finally:
        client.disconnect()


def _verify(expected: str, name: str, token: str) -> None:
    _check_token(token, expected)
    if _USERNAME_FILE.exists():
        saved = _USERNAME_FILE.read_text(encoding="utf-8").strip()
        if saved and saved.casefold() != name.casefold():
            raise LoginError("Сохранённый логин относится к другому аккаунту.")
    client = SteamClient()
    try:
        fix_packet_reader(client.connection)
        received = Event()
        client.once(EMsg.ClientLicenseList, lambda _: received.set())
        result = _cm_login_with_jwt(
            client, name, token, 30, forget_invalid=False
        )
        if result != EResult.OK or str(client.steam_id) != expected:
            raise LoginError("Steam CM не подтвердил вход в выбранный аккаунт.")
        if not received.wait(timeout=15):
            raise LoginError("Steam CM не прислал список лицензий.")
    finally:
        client.disconnect()


def login_qr(expected: str) -> None:
    """Открывает локальное окно только по явному запросу из CLI."""
    from .qr_window import run_window

    if not expected.isascii() or not expected.isdigit() or len(expected) != 17:
        raise LoginError("Проверьте steam_id в config.yaml.")

    def authenticate(display: Callable[[str | None], None]) -> tuple[str, str]:
        with gevent.Timeout(300, LoginError("Время входа истекло.")):
            name, token = _request(display)
            display(None)
            _verify(expected, name, token)
            return name, token

    with library_lock("licenses"):
        name, token = run_window(authenticate)
        _save_jwt_refresh(
            expected, token, _JWT_REFRESH_CLIENT_FILE, username=name
        )
