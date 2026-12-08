"""Реальный DPAPI на временных данных. Тесты не используют аккаунт Steam."""

import json

import pytest

from app.auth import jwt, protected


def test_migrates_once_and_round_trips(tmp_path):
    path = tmp_path / "cookie"
    value = "тестовый секрет || never-store-plaintext"
    path.write_text(value, encoding="utf8")
    assert protected.load_secret(path) == value
    encrypted = path.read_bytes()
    assert (
        encrypted.startswith(b"SAM-DPAPI:1:")
        and b"never-store-plaintext" not in encrypted
    )
    assert protected.load_secret(path) == value
    assert path.read_bytes() == encrypted


def test_jwt_uses_protected_storage(tmp_path, monkeypatch):
    path = tmp_path / "jwt_refresh.json"
    monkeypatch.setattr(jwt, "_CRED_DIR", tmp_path)
    jwt._save_jwt_refresh("123", "private-refresh", path)
    assert "private-refresh" not in path.read_text()
    assert jwt._load_refresh_token(path) == "private-refresh"
    assert json.loads(protected.load_secret(path))["steamid"] == "123"


def test_wrong_scope_or_corruption_preserves_ciphertext(tmp_path):
    source = tmp_path / "web"
    other = tmp_path / "client"
    protected.save_secret(source, "not-for-logs")
    for data in (
        source.read_bytes(),
        b"SAM-DPAPI:1:broken",
        b"SAM-DPAPI:2:unknown",
    ):
        other.write_bytes(data)
        with pytest.raises(protected.ProtectionError) as exc:
            protected.load_secret(other)
        assert "not-for-logs" not in str(exc.value)
        assert other.read_bytes() == data


@pytest.mark.parametrize("step", ["encrypt", "verify", "replace"])
def test_failure_keeps_previous_file(monkeypatch, tmp_path, step):
    path = tmp_path / "cookie"
    path.write_text("original")

    def fail(*a):
        raise OSError("failure")

    if step == "encrypt":
        monkeypatch.setattr(protected.win32crypt, "CryptProtectData", fail)
    elif step == "verify":
        monkeypatch.setattr(protected, "_decrypt", lambda *a: "different")
    else:
        monkeypatch.setattr(protected, "_atomic_write_text", fail)
    with pytest.raises((protected.ProtectionError, OSError)):
        protected.load_secret(path)
    assert path.read_text() == "original"
