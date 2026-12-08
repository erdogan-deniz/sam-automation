"""Проверки локального клиента перед запуском и записью результата SAM."""

from __future__ import annotations

import os

from app.config import Config
from app.steam.steam_registry import steamid64_to_id3


class SessionLost(RuntimeError):
    """Нельзя приписывать результат отдельной игре."""


def _active_account() -> int:
    import winreg

    import psutil
    import win32ts

    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam\ActiveProcess"
    ) as key:
        pid = int(winreg.QueryValueEx(key, "pid")[0])
        account = int(winreg.QueryValueEx(key, "ActiveUser")[0]) & 0xFFFFFFFF
    if not account or psutil.Process(pid).name().lower() != "steam.exe":
        return 0
    if win32ts.ProcessIdToSessionId(pid) != win32ts.ProcessIdToSessionId(
        os.getpid()
    ):
        return 0
    return account


def _desktop_available() -> bool:
    import win32api
    import win32service as ws
    import win32ts

    session = win32ts.ProcessIdToSessionId(os.getpid())
    if (
        win32ts.WTSQuerySessionInformation(
            None, session, win32ts.WTSConnectState
        )
        != win32ts.WTSActive
    ):
        return False
    current = ws.GetThreadDesktop(win32api.GetCurrentThreadId())
    active = ws.OpenInputDesktop(0, False, 1)  # DESKTOP_READOBJECTS
    try:
        return bool(
            ws.GetUserObjectInformation(current, ws.UOI_NAME)
            == ws.GetUserObjectInformation(active, ws.UOI_NAME)
        )
    finally:
        active.CloseDesktop()


def require_session(cfg: Config, *, desktop: bool = False) -> None:
    try:
        account = _active_account()
        if not account or account != steamid64_to_id3(cfg.steam_id):
            raise SessionLost("Нужный аккаунт не активен в клиенте Steam.")
        if desktop and not _desktop_available():
            raise SessionLost(
                "Окна SAM недоступны. Проверьте блокировку Windows или подключение к рабочему столу."
            )
    except SessionLost:
        raise
    except Exception as exc:
        raise SessionLost(
            "Не удалось подтвердить сеанс Steam или доступ к рабочему столу Windows."
        ) from exc
