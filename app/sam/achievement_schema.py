"""Названия достижений игры из локальной схемы Steam (UserGameStatsSchema).

SAM в сообщении об отказе называет достижение по API-имени (ACH_…), а в списке
окна показывает локализованное название. Связать их можно по схеме, которую
Steam кладёт в `appcache/stats/UserGameStatsSchema_<appid>.bin`.
"""

from __future__ import annotations

import logging
from pathlib import Path

import vdf

log = logging.getLogger("sam_automation")


def _all_languages(block: object) -> set[str]:
    """Значения всех языков из блока {token, english, russian, ...}."""
    if not isinstance(block, dict):
        return set()
    return {
        value
        for key, value in block.items()
        if key != "token" and isinstance(value, str) and value
    }


def _iter_achievements(stats: dict) -> list[dict]:
    """Все достижения схемы: блоки `bits` каждой статистики."""
    found: list[dict] = []
    for stat in stats.values():
        if not isinstance(stat, dict):
            continue
        bits = stat.get("bits")
        if not isinstance(bits, dict):
            continue
        found.extend(bit for bit in bits.values() if isinstance(bit, dict))
    return found


def achievement_labels(
    steam_path: str | None, appid: int, api_name: str
) -> tuple[set[str], set[str]]:
    """(названия, описания) достижения на всех языках; пустые — не нашлось.

    Названия берутся со всех языков: язык, на котором SAM показывает список,
    зависит от настроек Steam и от того, переведена ли игра.
    """
    if not steam_path:
        return set(), set()
    path = (
        Path(steam_path)
        / "appcache"
        / "stats"
        / f"UserGameStatsSchema_{appid}.bin"
    )
    try:
        schema = vdf.binary_loads(path.read_bytes())
        root = schema[next(iter(schema))]
        achievements = _iter_achievements(root["stats"])
    except (
        OSError,
        ValueError,
        KeyError,
        StopIteration,
        TypeError,
        SyntaxError,  # vdf так сообщает о битом бинарном файле
    ) as e:
        log.warning("Схема достижений %d не прочиталась: %s", appid, e)
        return set(), set()
    for bit in achievements:
        if bit.get("name") != api_name:
            continue
        display = bit.get("display")
        if not isinstance(display, dict):
            return set(), set()
        return _all_languages(display.get("name")), _all_languages(
            display.get("desc")
        )
    return set(), set()
