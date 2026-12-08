"""Resume-состояние авто-добавления каталога Steam в вишлист.

Зеркало app/free_games/state.py, свой каталог data/games/ids/wishlist/ (не
пересекается с free/achievements/cards/playtime).

  candidates.txt — universe минус owned/wishlisted/added/refused (все типы)
  candidates_<типы>.txt — то же для выбранных флагами типов (B-14), напр.
                   candidates_games.txt; отдельный файл, чтобы --list одного
                   набора типов не показывал кандидатов другого
  added.txt      — успешно добавлено (x-eresult=1) — skip
  refused.txt    — терминально (owned/уже-в-вишлисте/invalid) — skip
  error.txt      — транзиентная сетевая ошибка — восстановим --retry-errors
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from app.cache import GAMES_DIR
from app.id_file import (
    _append_id,
    _atomic_write_text,
    _locked,
    _read_ids_strict,
    _remove_locked,
    load_ids_file,
    read_ids_ordered,
    set_outcome,
)
from app.wishlist.content import ALL_TYPES, ordered

_WISHLIST_DIR = GAMES_DIR / "ids" / "wishlist"

CANDIDATES_FILE = _WISHLIST_DIR / "candidates.txt"
ADDED_FILE = _WISHLIST_DIR / "added.txt"
REFUSED_FILE = _WISHLIST_DIR / "refused.txt"
ERROR_FILE = _WISHLIST_DIR / "error.txt"


def candidates_file(types: Iterable[str] = ALL_TYPES) -> Path:
    """candidates.txt для всех типов, иначе candidates_<типы>.txt."""
    chosen = frozenset(types)
    if chosen == ALL_TYPES:
        return CANDIDATES_FILE
    return CANDIDATES_FILE.with_name(
        f"candidates_{'_'.join(ordered(chosen))}.txt"
    )


def load_candidates(types: Iterable[str] = ALL_TYPES) -> list[int]:
    """candidates с сохранением порядка обнаружения (дедуп первых вхождений)."""
    return read_ids_ordered(candidates_file(types))


def save_candidates(
    appids: list[int], types: Iterable[str] = ALL_TYPES
) -> None:
    """Атомарно перезаписывает candidates (числовая сортировка, дедуп)."""
    _atomic_write_text(
        candidates_file(types),
        "\n".join(str(i) for i in sorted(set(appids))) + "\n",
    )


# Каждое подтверждение сразу попадает на диск. Большой отсортированный
# список обновляем в конце серии и каждые 256 изменений.
_BATCH = ContextVar("wishlist_batch", default=False)
_BATCH_SIZE = 256


def _journal() -> Path:
    return ADDED_FILE.with_suffix(".pending")


def _changes() -> list[int]:
    try:
        lines = _journal().read_text(encoding="utf8").splitlines()
    except FileNotFoundError:
        return []
    changes = [int(line) for line in lines]
    if not changes or 0 in changes:
        raise ValueError("Повреждён журнал изменений вишлиста")
    return changes


def _snapshot_locked(changes: list[int]) -> set[int]:
    ids = _read_ids_strict(ADDED_FILE, reject_invalid=True)
    for delta in changes:
        if delta > 0:
            ids.add(delta)
        else:
            ids.discard(-delta)
    return ids


def _merge_locked(changes: list[int]) -> None:
    if changes:
        ids = _snapshot_locked(changes)
        # Повтор после сбоя между заменой и удалением журнала безопасен.
        _atomic_write_text(
            ADDED_FILE, "".join(f"{i}\n" for i in sorted(ids)), durable=True
        )
        _journal().unlink()


def load_added_ids() -> set[int]:
    with _locked(ADDED_FILE.parent):
        return _snapshot_locked(_changes())


@contextmanager
def batch_changes() -> Iterator[None]:
    token = _BATCH.set(True)
    try:
        yield
    finally:
        _BATCH.reset(token)
        if _journal().exists():
            with _locked(ADDED_FILE.parent):
                _merge_locked(_changes())


def _record(appid: int, *, added: bool) -> None:
    if appid <= 0:
        raise ValueError("Ожидается положительный AppID")
    with _locked(ADDED_FILE.parent):
        changes = _changes()
        changes.append(appid if added else -appid)
        _atomic_write_text(
            _journal(), "".join(f"{i}\n" for i in changes), durable=True
        )
        if added:
            _remove_locked(ERROR_FILE, appid)
        if not _BATCH.get() or len(changes) >= _BATCH_SIZE:
            _merge_locked(changes)


def load_refused_ids() -> set[int]:
    return load_ids_file(REFUSED_FILE)


def load_error_ids() -> set[int]:
    return load_ids_file(ERROR_FILE)


def mark_added(appid: int) -> None:
    _record(appid, added=True)


def unmark_added(appid: int) -> None:
    """Убирает appid из added.txt: удалён из вишлиста чисткой (B-18) —
    вышедшая игра снова попадёт в кандидатов."""
    _record(appid, added=False)


def mark_refused(appid: int) -> None:
    set_outcome(REFUSED_FILE, appid, (ERROR_FILE,))


def mark_error(appid: int) -> None:
    _append_id(ERROR_FILE, appid)


def clear_error_ids() -> None:
    """Удаляет error.txt (для --retry-errors — только транзиент, НЕ refused)."""
    if ERROR_FILE.exists():
        ERROR_FILE.unlink()


def clear_state() -> None:
    """Удаляет ВСЁ resume-состояние (--reset), кандидатов всех наборов типов."""
    paths = [
        CANDIDATES_FILE,
        *CANDIDATES_FILE.parent.glob("candidates_*.txt"),
        ADDED_FILE,
        REFUSED_FILE,
        ERROR_FILE,
    ]
    with _locked(ADDED_FILE.parent):
        for path in [*paths, _journal()]:
            path.unlink(missing_ok=True)
