"""Загрузка списка ID игр из конфигурации, файла или Steam API (с кэшем)."""

from __future__ import annotations

import logging
from pathlib import Path

from .cache import ALL_IDS_FILE
from .config import Config
from .id_file import read_ids_ordered

log = logging.getLogger("sam_automation")


def load_game_ids(cfg: Config) -> list[int]:
    """Собирает итоговый список ID игр из доступных источников.

    Приоритет: config.game_ids → all.txt → cfg.game_ids_file.
    Для сбора ID из Steam-источников используй scripts/scan_library.py.
    """
    ids: list[int] = list(cfg.game_ids)

    # Если all.txt существует и нет явных переопределений — читаем из него
    if not ids and not cfg.game_ids_file and ALL_IDS_FILE.exists():
        ids = read_ids_ordered(ALL_IDS_FILE)
        log.info("Загружено %d игр из all.txt", len(ids))

    # Загружаем из файла, если указан
    if cfg.game_ids_file:
        file_path = Path(cfg.game_ids_file)
        if file_path.exists():
            ids.extend(read_ids_ordered(file_path))
        else:
            log.warning("Файл game_ids не найден: %s", file_path)

    # Убираем дубликаты, сохраняя порядок
    seen = set()
    unique: list[int] = []
    for gid in ids:
        if gid > 0 and gid not in seen:
            seen.add(gid)
            unique.append(gid)

    # Исключаем exclude_ids
    exclude = set(cfg.exclude_ids)
    result = [gid for gid in unique if gid not in exclude]

    if exclude:
        excluded_count = len(unique) - len(result)
        if excluded_count:
            log.info("Исключено %d игр из списка", excluded_count)

    return result
