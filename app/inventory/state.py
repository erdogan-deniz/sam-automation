"""Состояние распродажи инвентаря: data/games/ids/inventory_sale/ (B-16).

Ключ — assetid предмета (id-файлы числовые, atomic-запись `app/id_file.py`).
Пишется СРАЗУ после каждого предмета: жёсткий килл не теряет сделанное.

listed.txt   — лот выставлен или найден среди активных (последний известный статус)
sold.txt     — продажа подтверждена историей Steam
pending.txt  — лот выставлен, ждёт подтверждения в мобильном Steam Guard
               (это НЕ «продано»: пока владелец не подтвердил, лота нет)
ground.txt   — разобран на самоцветы
refused.txt  — Steam отказал (терминал, повторно не пробуем)
uncertain.txt — запрос начат, итог пока не подтверждён. Сверить вручную.
"""

from __future__ import annotations

from app.cache import GAMES_DIR
from app.id_file import (
    _atomic_write_text,
    _locked,
    _read_ids_strict,
    _remove_id,
    load_ids_file,
    set_outcome,
)

_STATE_DIR = GAMES_DIR / "ids" / "inventory_sale"

UNCERTAIN_FILE = _STATE_DIR / "uncertain.txt"
SOLD_FILE = _STATE_DIR / "sold.txt"
LISTED_FILE = _STATE_DIR / "listed.txt"
PENDING_FILE = _STATE_DIR / "pending.txt"
GROUND_FILE = _STATE_DIR / "ground.txt"
REFUSED_FILE = _STATE_DIR / "refused.txt"


def _files() -> tuple:  # type: ignore[type-arg]
    return (LISTED_FILE, PENDING_FILE, GROUND_FILE, REFUSED_FILE, SOLD_FILE)


def mark_listed(assetid: int) -> None:
    set_outcome(LISTED_FILE, assetid, (UNCERTAIN_FILE,))


def mark_pending(assetid: int) -> None:
    set_outcome(PENDING_FILE, assetid, (UNCERTAIN_FILE,))


def mark_ground(assetid: int) -> None:
    set_outcome(GROUND_FILE, assetid, (UNCERTAIN_FILE,))


def mark_refused(assetid: int) -> None:
    set_outcome(REFUSED_FILE, assetid, (UNCERTAIN_FILE,))


def load_listed() -> set[int]:
    return load_ids_file(LISTED_FILE)


def load_sold() -> set[int]:
    return _read_ids_strict(SOLD_FILE, reject_invalid=True)


def load_pending() -> set[int]:
    return load_ids_file(PENDING_FILE)


def load_handled() -> set[int]:
    """Все assetid, которые больше не трогаем."""
    handled = _read_ids_strict(UNCERTAIN_FILE)
    for path in _files():
        handled |= load_ids_file(path)
    return handled


def reset() -> None:
    """Сброс рабочих очередей не стирает подтверждённые продажи."""
    for path in (LISTED_FILE, PENDING_FILE, GROUND_FILE, REFUSED_FILE):
        if path.exists():
            path.unlink()


def reserve(assetid: int) -> bool:
    """До POST исключаем повтор даже при сбое процесса или втором запуске."""
    with _locked(UNCERTAIN_FILE.parent):
        pending = _read_ids_strict(UNCERTAIN_FILE)
        if assetid in pending or any(
            assetid in _read_ids_strict(p) for p in _files()
        ):
            return False
        pending.add(assetid)
        _atomic_write_text(
            UNCERTAIN_FILE, "".join(f"{i}\n" for i in sorted(pending))
        )
        return True


def release(assetid: int) -> None:
    _remove_id(UNCERTAIN_FILE, assetid)


def tracked_lots() -> set[int]:
    with _locked(PENDING_FILE.parent):
        return _read_ids_strict(
            PENDING_FILE, reject_invalid=True
        ) | _read_ids_strict(LISTED_FILE, reject_invalid=True)


def reconcile(active: set[int], sold: set[int], expected: set[int]) -> None:
    """Сначала записываем назначение. Повтор после сбоя убирает дубли."""
    with _locked(PENDING_FILE.parent):
        pending, listed, done = (
            _read_ids_strict(path, reject_invalid=True)
            for path in (PENDING_FILE, LISTED_FILE, SOLD_FILE)
        )
        if pending | listed != expected or not (active | sold) <= expected:
            raise ValueError("Журнал изменился, повторите сверку")
        if active & (sold | done):
            raise ValueError("Противоречивые статусы лота")
        done |= sold
        rows = [
            (SOLD_FILE, done),
            (LISTED_FILE, (listed | active) - done),
            (PENDING_FILE, pending - active - done),
        ]
        for path, ids in rows:
            if ids != _read_ids_strict(path, reject_invalid=True):
                _atomic_write_text(
                    path, "".join(f"{i}\n" for i in sorted(ids)), durable=True
                )
