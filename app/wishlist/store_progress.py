"""Промежуточные ответы публичного GetItems (US, english, include_release)."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import NamedTuple

from app.cache import DATA_DIR

_PATH = DATA_DIR / "store-us-en-v1.sqlite3"
_MAX_AGE = 30 * 3600  # можно продолжить и в следующую ночь


class Item(NamedTuple):
    available: bool
    free: bool
    coming: bool
    parent: int


@contextmanager
def progress(enabled: bool) -> Iterator[sqlite3.Connection | None]:
    if not enabled:
        yield None
        return
    _PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(_PATH, timeout=10)
    try:
        now = time.time()
        with db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY, available INTEGER, free INTEGER, coming INTEGER, parent INTEGER, seen REAL)"
            )
            db.execute(
                "DELETE FROM items WHERE seen NOT BETWEEN ? AND ?",
                (now - _MAX_AGE, now),
            )
        yield db
    finally:
        db.close()


def load(db: sqlite3.Connection, requested: set[int]) -> dict[int, Item]:
    return {
        gid: Item(bool(ok), bool(free), bool(coming), parent)
        for gid, ok, free, coming, parent in db.execute(
            "SELECT id,available,free,coming,parent FROM items"
        )
        if gid in requested
    }


def save(db: sqlite3.Connection, batch: dict[int, Item]) -> None:
    now = time.time()
    with db:
        db.executemany(
            "INSERT OR REPLACE INTO items VALUES (?,?,?,?,?,?)",
            ((gid, *item, now) for gid, item in batch.items()),
        )


def finish(db: sqlite3.Connection, requested: set[int]) -> None:
    with db:
        db.executemany(
            "DELETE FROM items WHERE id=?", ((gid,) for gid in requested)
        )
