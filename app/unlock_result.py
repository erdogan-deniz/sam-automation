"""Тип результата разблокировки достижений одной игры."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class UnlockResult:
    """Результат обработки одной игры."""

    game_id: int
    total: int = 0
    newly_unlocked: int = 0
    skipped: bool = False
    skip_reason: str = ""
    # API-имена достижений, которые SAM отказался выставить (их пропустили,
    # остальные сохранены).
    rejected: list[str] = field(default_factory=list)
