"""Тесты для app/sam/sam_downloader.py."""

from __future__ import annotations

import hashlib
import io
import json
import urllib.error
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import app.sam.sam_downloader as dl
from app.sam.sam_downloader import (
    _fetch_latest_release,
    _read_installed_tag,
    _read_installed_version,
    check_for_update,
    download_sam,
    ensure_sam,
)

# ── Shared test helpers ───────────────────────────────────────────────────────


def _make_release(tag: str = "r68") -> dict:
    """Строит минимальный словарь релиза GitHub API с одним ZIP-ассетом."""
    return {
        "tag_name": tag,
        "assets": [
            {
                "name": f"SteamAchievementManager-{tag}.zip",
                "digest": "sha256:"
                + hashlib.sha256(_make_zip_bytes()).hexdigest(),
                "browser_download_url": f"https://github.com/gibbed/SteamAchievementManager/releases/download/{tag}/SteamAchievementManager-{tag}.zip",
            }
        ],
    }


def _make_zip_bytes() -> bytes:
    """Создаёт in-memory ZIP с SAM.Game.exe внутри."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name in sorted(dl.install.REQUIRED):
            zf.writestr(zipfile.ZipInfo(name), b"MZfake")
    return buf.getvalue()


def _make_url_mock(data: bytes) -> MagicMock:
    """Возвращает context-manager mock для urllib.request.urlopen."""
    mock = MagicMock()
    mock.read.return_value = data
    mock.__enter__ = lambda s: s
    mock.__exit__ = MagicMock(return_value=False)
    return mock


def _setup_sam_dir(tmp_path: Path, installed_tag: str | None) -> Path:
    """Создаёт фейковую директорию с exe и опциональным .sam_version."""
    exe = tmp_path / "SAM.Game.exe"
    for name in dl.install.REQUIRED:
        (tmp_path / name).write_bytes(b"fake")
    if installed_tag is not None:
        (tmp_path / ".sam_version").write_text(installed_tag)
    return exe


def test_read_installed_version_returns_tag(tmp_path: Path) -> None:
    (tmp_path / ".sam_version").write_text("r68\n", encoding="utf-8")
    assert _read_installed_version(tmp_path) == "r68"


def test_read_installed_version_missing_returns_none(tmp_path: Path) -> None:
    assert _read_installed_version(tmp_path) is None


def test_read_installed_version_strips_whitespace(tmp_path: Path) -> None:
    (tmp_path / ".sam_version").write_text("  r68  \n", encoding="utf-8")
    assert _read_installed_version(tmp_path) == "r68"


# ── _read_installed_tag ───────────────────────────────────────────────────────


def test_read_installed_tag_reads_sam_version(tmp_path: Path) -> None:
    (tmp_path / ".sam_version").write_text("r217")
    assert _read_installed_tag(tmp_path) == "r217"


def test_read_installed_tag_none_when_absent(tmp_path: Path) -> None:
    assert _read_installed_tag(tmp_path) is None


def test_check_for_update_compares_tag_not_pe_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Реальный SAM.Game.exe отдаёт PE-версию 'x.y.z', тег GitHub — 'rNN'.
    # Сравнивать надо тег-с-тегом (.sam_version), иначе обновление «доступно»
    # КАЖДЫЙ запуск → вечный промпт 'Обновить?'. Симулируем PE-present, мокнув
    # _read_installed_version на 'x.y.z'; настоящий тег в .sam_version совпадает.
    (tmp_path / ".sam_version").write_text("r217")
    exe = tmp_path / "SAM.Game.exe"
    for name in dl.install.REQUIRED:
        (tmp_path / name).write_bytes(b"fake")
    monkeypatch.setattr(dl, "_read_installed_version", lambda _d: "7.0.217")
    monkeypatch.setattr(
        dl, "_fetch_latest_release", lambda: _make_release("r217")
    )
    monkeypatch.setattr(
        "builtins.input",
        lambda *a, **k: pytest.fail("актуальная версия — не спрашивать"),
    )
    assert check_for_update(str(exe)) is None


# ── _fetch_latest_release ─────────────────────────────────────────────────────


def test_fetch_latest_release_returns_dict() -> None:
    release = _make_release("r68")
    mock_resp = _make_url_mock(json.dumps(release).encode())
    with patch(
        "app.sam.sam_downloader.urllib.request.urlopen", return_value=mock_resp
    ):
        result = _fetch_latest_release()
    assert result["tag_name"] == "r68"
    assert len(result["assets"]) == 1


def test_fetch_latest_release_raises_on_network_error() -> None:
    """Сетевая ошибка → RuntimeError (caller ensure_sam/farm ловит его),
    исходная причина сохранена в __cause__ — не теряется и не крашит сырьём."""
    with patch(
        "app.sam.sam_downloader.urllib.request.urlopen",
        side_effect=urllib.error.URLError("timeout"),
    ):
        with pytest.raises(RuntimeError) as exc:
            _fetch_latest_release()
    assert isinstance(exc.value.__cause__, urllib.error.URLError)


# ── download_sam ──────────────────────────────────────────────────────────────


def test_download_sam_saves_version(tmp_path: Path) -> None:
    release = _make_release("r68")
    with (
        patch(
            "app.sam.sam_downloader._fetch_latest_release", return_value=release
        ),
        patch(
            "app.sam.sam_downloader.urllib.request.urlopen",
            return_value=_make_url_mock(_make_zip_bytes()),
        ),
    ):
        download_sam(str(tmp_path))
    assert (tmp_path / ".sam_version").read_text(encoding="utf-8") == "r68"


def test_download_sam_uses_provided_release(tmp_path: Path) -> None:
    """Если release передан — _fetch_latest_release не вызывается."""
    release = _make_release("r69")
    with (
        patch("app.sam.sam_downloader._fetch_latest_release") as mock_fetch,
        patch(
            "app.sam.sam_downloader.urllib.request.urlopen",
            return_value=_make_url_mock(_make_zip_bytes()),
        ),
    ):
        download_sam(str(tmp_path), release=release)
        mock_fetch.assert_not_called()
    assert (tmp_path / ".sam_version").read_text(encoding="utf-8") == "r69"


# ── check_for_update ──────────────────────────────────────────────────────────


def test_check_for_update_returns_none_when_up_to_date(tmp_path: Path) -> None:
    exe = _setup_sam_dir(tmp_path, "r68")
    with patch(
        "app.sam.sam_downloader._fetch_latest_release",
        return_value=_make_release("r68"),
    ):
        assert check_for_update(str(exe)) is None


def test_check_for_update_returns_none_when_user_declines(
    tmp_path: Path,
) -> None:
    exe = _setup_sam_dir(tmp_path, "r68")
    with (
        patch(
            "app.sam.sam_downloader._fetch_latest_release",
            return_value=_make_release("r69"),
        ),
        patch("builtins.input", return_value="n"),
    ):
        assert check_for_update(str(exe)) is None


def test_check_for_update_returns_new_path_when_user_accepts(
    tmp_path: Path,
) -> None:
    exe = _setup_sam_dir(tmp_path, "r68")
    new_exe = str(exe)
    release = _make_release("r69")
    with (
        patch(
            "app.sam.sam_downloader._fetch_latest_release", return_value=release
        ),
        patch("builtins.input", return_value="yes"),
        patch(
            "app.sam.sam_downloader.download_sam", return_value=new_exe
        ) as mock_dl,
    ):
        result = check_for_update(str(exe))
    assert result == new_exe
    mock_dl.assert_called_once_with(str(tmp_path), release=release)


def test_check_for_update_returns_none_on_eof(tmp_path: Path) -> None:
    exe = _setup_sam_dir(tmp_path, "r68")
    with (
        patch(
            "app.sam.sam_downloader._fetch_latest_release",
            return_value=_make_release("r69"),
        ),
        patch("builtins.input", side_effect=EOFError),
    ):
        assert check_for_update(str(exe)) is None


def test_check_for_update_prompts_when_version_unknown(tmp_path: Path) -> None:
    """Если .sam_version отсутствует — всё равно спрашивает пользователя."""
    exe = _setup_sam_dir(tmp_path, None)
    with (
        patch(
            "app.sam.sam_downloader._fetch_latest_release",
            return_value=_make_release("r69"),
        ),
        patch("builtins.input", return_value="n") as mock_input,
    ):
        check_for_update(str(exe))
    mock_input.assert_called_once_with(
        "Обновить приложение SAM до последней версии? [YES/NO]: "
    )


def test_check_for_update_returns_new_path_when_version_unknown_and_accepts(
    tmp_path: Path,
) -> None:
    """Версия неизвестна + пользователь согласился → возвращает новый путь."""
    exe = _setup_sam_dir(tmp_path, None)
    new_exe = str(exe)
    release = _make_release("r69")
    with (
        patch(
            "app.sam.sam_downloader._fetch_latest_release", return_value=release
        ),
        patch("builtins.input", return_value="yes"),
        patch(
            "app.sam.sam_downloader.download_sam", return_value=new_exe
        ) as mock_dl,
    ):
        result = check_for_update(str(exe))
    assert result == new_exe
    mock_dl.assert_called_once_with(str(tmp_path), release=release)


# ── ensure_sam ────────────────────────────────────────────────────────────────


def test_ensure_sam_returns_updated_path_after_update(tmp_path: Path) -> None:
    exe = tmp_path / "SAM.Game.exe"
    for name in dl.install.REQUIRED:
        (tmp_path / name).write_bytes(b"fake")
    new_path = str(tmp_path / "sub" / "SAM.Game.exe")
    with patch(
        "app.sam.sam_downloader.check_for_update", return_value=new_path
    ):
        assert ensure_sam(str(exe)) == new_path


def test_ensure_sam_returns_original_path_when_no_update(
    tmp_path: Path,
) -> None:
    exe = tmp_path / "SAM.Game.exe"
    for name in dl.install.REQUIRED:
        (tmp_path / name).write_bytes(b"fake")
    with patch("app.sam.sam_downloader.check_for_update", return_value=None):
        assert ensure_sam(str(exe)) == str(exe)


def test_ensure_sam_continues_on_network_error(tmp_path: Path) -> None:
    """Ошибка сети при проверке обновлений — скрипт продолжает работу."""
    exe = tmp_path / "SAM.Game.exe"
    for name in dl.install.REQUIRED:
        (tmp_path / name).write_bytes(b"fake")
    with patch(
        "app.sam.sam_downloader.check_for_update",
        side_effect=urllib.error.URLError("timeout"),
    ):
        assert ensure_sam(str(exe)) == str(exe)


def test_ensure_sam_downloads_when_exe_missing(tmp_path: Path) -> None:
    exe_path = str(tmp_path / "SAM.Game.exe")
    expected = str(tmp_path / "SAM.Game.exe")
    with patch(
        "app.sam.sam_downloader.download_sam", return_value=expected
    ) as mock_dl:
        result = ensure_sam(exe_path)
    assert result == expected
    mock_dl.assert_called_once_with(str(tmp_path))


def test_ensure_sam_directory_path_is_not_sam(tmp_path: Path) -> None:
    """Существующая папка — не SAM.Game.exe: exists() был бы True и скачивание
    молча пропускалось бы (так же вёл себя пустой путь: Path("") — это ".")."""
    sam_dir = tmp_path / "SAM"
    sam_dir.mkdir()
    with (
        patch(
            "app.sam.sam_downloader.download_sam",
            return_value=str(sam_dir / "SAM.Game.exe"),
        ) as mock_dl,
        patch("app.sam.sam_downloader.check_for_update") as mock_upd,
    ):
        ensure_sam(str(sam_dir))
    mock_dl.assert_called_once()
    mock_upd.assert_not_called()


@pytest.mark.parametrize(
    "case",
    [
        "digest",
        "missing_digest",
        "url",
        "duplicate",
        "missing_file",
        "traversal",
        "invalid_binary",
    ],
)
def test_invalid_release_leaves_installation_untouched(tmp_path, case):
    _setup_sam_dir(tmp_path, "old")
    release = _make_release()
    asset = release["assets"][0]
    data = _make_zip_bytes()
    if case == "digest":
        asset["digest"] = "sha256:" + "0" * 64
    elif case == "missing_digest":
        del asset["digest"]
    elif case == "url":
        asset["browser_download_url"] = "https://example.com/wrong.zip"
    elif case == "duplicate":
        release["assets"].append(asset)
    else:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            for name in dl.install.REQUIRED:
                if case == "missing_file" and name == "SAM.API.dll":
                    continue
                archive.writestr(
                    name, b"bad" if case == "invalid_binary" else b"MZ"
                )
            if case == "traversal":
                archive.writestr("../escape", b"invalid")
        data = buf.getvalue()
        asset["digest"] = "sha256:" + hashlib.sha256(data).hexdigest()
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    with (
        patch("urllib.request.urlopen", return_value=_make_url_mock(data)),
        pytest.raises(RuntimeError),
    ):
        download_sam(str(tmp_path), release)
    assert before == {p.name: p.read_bytes() for p in tmp_path.iterdir()}


def test_locked_exe_rolls_back_and_retry_repairs(tmp_path, monkeypatch):
    exe = _setup_sam_dir(tmp_path, "old")
    (tmp_path / "notes.txt").write_text("keep")
    replace = dl.install._replace

    def fail(path, data):
        if path == exe:
            raise PermissionError("locked")
        replace(path, data)

    with patch(
        "urllib.request.urlopen", return_value=_make_url_mock(_make_zip_bytes())
    ):
        with monkeypatch.context() as m:
            m.setattr(dl.install, "_replace", fail)
            with pytest.raises(RuntimeError, match="locked"):
                download_sam(str(tmp_path), _make_release())
        assert all(
            (tmp_path / name).read_bytes() == b"fake"
            for name in dl.install.REQUIRED
        )
        assert _read_installed_tag(tmp_path) == "old"
        assert not (tmp_path / ".sam_hashes.json").exists()
        assert not (tmp_path / ".sam-rollback.json").exists()
        download_sam(str(tmp_path), _make_release())
    assert _read_installed_tag(tmp_path) == "r68"
    assert dl.install.intact(tmp_path)
    assert (tmp_path / "notes.txt").read_text() == "keep"
    exe.write_bytes(b"changed")
    assert not dl.install.intact(tmp_path)
    monkeypatch.setattr(dl, "_fetch_latest_release", lambda: _make_release())
    monkeypatch.setattr("builtins.input", lambda *_: "no")
    with pytest.raises(RuntimeError):
        ensure_sam(str(exe))


def test_crash_before_tag_recovers_on_next_start(tmp_path, monkeypatch):
    exe = _setup_sam_dir(tmp_path, "old")
    replace = dl.install._replace

    def interrupt(path, data):
        if path.name == ".sam_version":
            raise KeyboardInterrupt
        replace(path, data)

    with monkeypatch.context() as m:
        m.setattr(dl.install, "_replace", interrupt)
        # Имитируем завершение процесса без выполнения блока отката.
        m.setattr(dl.install, "_restore", lambda *_: None)
        with pytest.raises(KeyboardInterrupt):
            dl.install.install(
                tmp_path, {n: b"MZnew" for n in dl.install.REQUIRED}, "new"
            )
    assert exe.read_bytes() == b"MZnew"
    assert _read_installed_tag(tmp_path) == "old"
    monkeypatch.setattr(dl, "check_for_update", lambda *_: None)
    assert ensure_sam(str(exe)) == str(exe)
    assert exe.read_bytes() == b"fake"
    assert not (tmp_path / ".sam_hashes.json").exists()
    assert not (tmp_path / ".sam-rollback.json").exists()


def test_invalid_manifest_blocks_offline_start(tmp_path, monkeypatch):
    exe = _setup_sam_dir(tmp_path, "old")
    (tmp_path / ".sam_hashes.json").write_bytes(b"{")
    monkeypatch.setattr(
        dl,
        "_fetch_latest_release",
        lambda: (_ for _ in ()).throw(OSError("offline")),
    )
    with pytest.raises(RuntimeError, match="повреждён"):
        ensure_sam(str(exe))


def test_windows_file_lock_restores_previous_files(tmp_path):
    import win32con
    import win32file

    exe = _setup_sam_dir(tmp_path, "old")
    handle = win32file.CreateFile(
        str(exe),
        win32con.GENERIC_READ,
        win32con.FILE_SHARE_READ,
        None,
        win32con.OPEN_EXISTING,
        0,
        None,
    )
    files = {
        "SAM.API.dll": b"MZnew",
        "SAM.Game.exe": b"MZnew",
        "SAM.Picker.exe": b"MZnew",
    }
    try:
        with pytest.raises(PermissionError):
            dl.install.install(tmp_path, files, "new")
    finally:
        handle.Close()
    assert _read_installed_tag(tmp_path) == "old"
    assert all((tmp_path / name).read_bytes() == b"fake" for name in files)
    dl.install.install(tmp_path, files, "new")
    assert dl.install.intact(tmp_path)
    assert _read_installed_tag(tmp_path) == "new"
