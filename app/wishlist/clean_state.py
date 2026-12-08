"""Состояние чистки вишлиста (B-17/B-18): свой каталог data/games/ids/wishlist_clean/.

candidates.txt — что удалить: бесплатное и/или не вышедшее из вишлиста,
                 перезаписывается каждым discover
removed.txt    — удалено (или Steam ответил, что позиции уже нет)
"""

from __future__ import annotations

from app.cache import GAMES_DIR
from app.id_file import (
    _append_locked,
    _atomic_write_text,
    _locked,
    load_ids_file,
    read_ids_ordered,
)

_CLEAN_DIR = GAMES_DIR / "ids" / "wishlist_clean"

CANDIDATES_FILE = _CLEAN_DIR / "candidates.txt"
REMOVED_FILE = _CLEAN_DIR / "removed.txt"


def load_candidates(*, steam_id: str | None = None) -> list[int]:
    if steam_id is not None:
        lines = CANDIDATES_FILE.read_text(encoding="utf8").splitlines()
        if not lines or lines[0] != f"# steam_id={steam_id}":
            raise ValueError(
                "Список не привязан к этому аккаунту. Сначала запустите clean_wishlist без --saved и --remove."
            )
        if lines[1:2] == ["# pending"]:
            return [int(line) for line in lines[2:] if line.strip()]
        # Прежний формат содержал уже обработанные позиции.
        removed = load_removed_ids()
        return [
            int(line)
            for line in lines[1:]
            if line.strip() and int(line) not in removed
        ]
    return read_ids_ordered(CANDIDATES_FILE)


def save_candidates(appids: list[int], *, steam_id: str) -> None:
    """Атомарно перезаписывает candidates.txt (числовая сортировка, дедуп)."""
    with _locked(CANDIDATES_FILE.parent):
        _atomic_write_text(
            CANDIDATES_FILE,
            f"# steam_id={steam_id}\n# pending\n"
            + "\n".join(str(i) for i in sorted(set(appids)))
            + "\n",
        )


def load_removed_ids() -> set[int]:
    return load_ids_file(REMOVED_FILE)


def mark_removed(appid: int) -> None:
    with _locked(CANDIDATES_FILE.parent):
        _append_locked(REMOVED_FILE, appid)
        if CANDIDATES_FILE.exists():
            lines = CANDIDATES_FILE.read_text(encoding="utf8").splitlines()
            if lines[1:2] == ["# pending"] and str(appid) in lines:
                lines.remove(str(appid))
                _atomic_write_text(CANDIDATES_FILE, "\n".join(lines) + "\n")
