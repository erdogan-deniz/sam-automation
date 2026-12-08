"""Проверка комплекта SAM и восстановление прерванной установки."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import tempfile
import zipfile
from pathlib import Path

from app.id_file import _locked

REQUIRED = {"SAM.Game.exe", "SAM.Picker.exe", "SAM.API.dll"}
_ALLOWED = REQUIRED | {"LICENSE.txt", "git-log.txt"}
_VERSION = ".sam_version"
_MANIFEST = ".sam_hashes.json"
_JOURNAL = ".sam-rollback.json"
MAX_BYTES = 32 * 1024 * 1024


def unpack(data: bytes, digest: str) -> dict[str, bytes]:
    if (
        len(data) > MAX_BYTES
        or "sha256:" + hashlib.sha256(data).hexdigest() != digest
    ):
        raise RuntimeError(
            "Размер или SHA-256 архива SAM не совпадает с релизом"
        )
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = archive.namelist()
        if (
            len(names) != len(set(names))
            or not REQUIRED <= set(names) <= _ALLOWED
        ):
            raise RuntimeError("Неожиданный состав архива SAM")
        if sum(entry.file_size for entry in archive.infolist()) > MAX_BYTES:
            raise RuntimeError("Слишком большой архив SAM")
        files = {name: archive.read(name) for name in names}
    if any(not files[name].startswith(b"MZ") for name in REQUIRED):
        raise RuntimeError("В архиве отсутствует исполняемый файл Windows")
    return files


def _replace(path: Path, data: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _current(path: Path) -> bytes | None:
    if path.is_symlink():
        raise RuntimeError(f"Неожиданная ссылка в каталоге SAM: {path.name}")
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _restore(target: Path) -> None:
    journal = target / _JOURNAL
    if not journal.exists():
        return
    changes = json.loads(journal.read_bytes())
    if not changes or not set(changes) <= (_ALLOWED | {_VERSION, _MANIFEST}):
        raise RuntimeError("Некорректный журнал установки SAM")
    for name, (encoded, expected) in reversed(list(changes.items())):
        path = target / name
        old = (
            None
            if encoded is None
            else base64.b64decode(encoded, validate=True)
        )
        actual = _current(path)
        if actual == old:
            continue
        if actual is None or _hash(actual) != expected:
            raise RuntimeError(
                f"После прерывания изменён {name}. Проверьте {journal}"
            )
        if old is None:
            path.unlink()
        else:
            _replace(path, old)
    journal.unlink()


def recover(target: Path) -> None:
    try:
        with _locked(target):
            _restore(target)
    except Exception as exc:
        raise RuntimeError(
            f"Нельзя запускать SAM до восстановления установки: {exc}"
        ) from exc


def intact(target: Path) -> bool:
    """Для старых ручных установок проверяем наличие обязательных файлов."""
    with _locked(target):
        _restore(target)
        if not all((target / name).is_file() for name in REQUIRED):
            return False
        raw = _current(target / _MANIFEST)
        if raw is None:
            return True
        try:
            hashes = json.loads(raw)
        except ValueError:
            return False
        if not isinstance(hashes, dict) or not (REQUIRED | {_VERSION}) <= set(
            hashes
        ) <= (_ALLOWED | {_VERSION}):
            return False
        for name, digest in hashes.items():
            data = _current(target / name)
            if data is None or _hash(data) != digest:
                return False
        return True


def install(target: Path, files: dict[str, bytes], tag: str) -> None:
    if not REQUIRED <= set(files) <= _ALLOWED or not tag.strip():
        raise RuntimeError("Неполный комплект SAM или пустая версия")
    version = tag.encode()
    hashes = {name: _hash(data) for name, data in files.items()}
    hashes[_VERSION] = _hash(version)
    outputs = {
        **files,
        _MANIFEST: json.dumps(hashes, sort_keys=True).encode(),
        _VERSION: version,
    }
    with _locked(target):
        _restore(target)
        changes = {}
        for name, data in outputs.items():
            old = _current(target / name)
            if old != data:
                changes[name] = (
                    None
                    if old is None
                    else base64.b64encode(old).decode("ascii"),
                    _hash(data),
                )
        if not changes:
            return
        journal = target / _JOURNAL
        _replace(journal, json.dumps(changes).encode())
        try:
            for name in changes:
                encoded, _ = changes[name]
                before = None if encoded is None else base64.b64decode(encoded)
                if _current(target / name) != before:
                    raise RuntimeError(f"Во время установки изменён {name}")
                _replace(target / name, outputs[name])
                if _current(target / name) != outputs[name]:
                    raise RuntimeError(
                        f"Не удалось проверить {name} после записи"
                    )
            journal.unlink()
        except BaseException:
            _restore(target)
            raise
