from types import SimpleNamespace

import pytest

from app.sam import session_guard as guard

CFG = SimpleNamespace(steam_id=str(76561197960265728 + 123))


@pytest.mark.parametrize("account", [0, 456])
def test_wrong_or_missing_user(monkeypatch, account):
    monkeypatch.setattr(guard, "_active_account", lambda: account)
    with pytest.raises(guard.SessionLost):
        guard.require_session(CFG)


def test_locked_desktop_only_blocks_interactive_work(monkeypatch):
    monkeypatch.setattr(guard, "_active_account", lambda: 123)
    monkeypatch.setattr(guard, "_desktop_available", lambda: False)
    guard.require_session(CFG)
    with pytest.raises(guard.SessionLost):
        guard.require_session(CFG, desktop=True)


def test_access_denied_is_session_failure(monkeypatch):
    monkeypatch.setattr(guard, "_active_account", lambda: 123)

    def denied():
        raise PermissionError

    monkeypatch.setattr(guard, "_desktop_available", denied)
    with pytest.raises(guard.SessionLost):
        guard.require_session(CFG, desktop=True)
