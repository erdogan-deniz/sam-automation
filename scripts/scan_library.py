"""Сканирование библиотеки Steam → запись all.txt.

Собирает ID из трёх источников:
  1. localconfig.vdf — локальная история этой машины (основной источник)
  2. Steam API       — купленные игры (без никогда не запускавшихся F2P)
  3. Steam CM        — все лицензии аккаунта (требует логин, самый полный)

Использование:
    python scripts/scan_library.py  # читает config.yaml, пишет all.txt
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import argparse
import logging
from contextlib import nullcontext

from app.cache import ALL_IDS_FILE, save_game_names
from app.cli import casefold_options
from app.config import load_config
from app.id_file import _atomic_write_text, _locked, _read_ids_strict
from app.logging_setup import SEPARATOR, setup_logging
from app.steam import find_steam_path, resolve_steam_id
from app.steam.steam_api import fetch_owned_games_with_status
from app.steam.steam_local import read_library_with_status
from app.validator import validate

log = logging.getLogger("sam_automation")

Source = tuple[list[int], bool]


def _read_vdf_ids(steam_path: str | None, steam_id: str) -> Source:
    if not steam_path:
        return [], False
    try:
        return read_library_with_status(steam_path, steam_id)
    except Exception as e:
        log.warning("localconfig.vdf: %s", e)
        return [], False


def _read_api_ids(
    api_key: str, steam_id: str, *, dry_run: bool = False
) -> Source:
    try:
        games, complete = fetch_owned_games_with_status(api_key, steam_id)
    except Exception as e:
        log.warning("Steam API: %s", type(e).__name__)
        return [], False
    names = {g["appid"]: g["name"] for g in games if g.get("name")}
    if names and not dry_run:
        try:
            save_game_names(names)
        except Exception as e:
            log.warning("Не удалось сохранить имена игр: %s", e)
    return [g["appid"] for g in games], complete


def _read_cm_ids(
    steam_path: str | None, steam_id: str, *, dry_run: bool = False
) -> Source:
    if not steam_path:
        return [], False
    from app.steam.packageinfo import expand_packages_with_status
    from app.steam.steam_cm import cm_session

    try:
        with cm_session(interactive=not dry_run, token_only=dry_run) as client:
            if client is None or str(client.steam_id) != steam_id:
                log.warning("Steam CM не подтвердил нужный аккаунт")
                return [], False
            packages = set(client.licenses)
        return expand_packages_with_status(steam_path, packages)
    except Exception as e:
        log.warning("Steam CM: %s", type(e).__name__)
        return [], False


def _existing() -> set[int]:
    ids = _read_ids_strict(ALL_IDS_FILE, reject_invalid=True)
    if any(i <= 0 for i in ids):
        raise ValueError("В all.txt найден неположительный ID")
    return ids


def main(allow_shrink: bool = False, *, dry_run: bool = False) -> None:
    """По умолчанию только пополняет список. Код 2 означает неполную сверку."""
    print()

    setup_logging(verbose=False, name="scan_library", category="scan_library")
    log.info("Сканирование приложений библиотеки Steam")
    log.info(SEPARATOR)
    cfg = load_config()

    # Резолвим Steam ID (vanity-имя/URL → ID64) ДО валидации: validate шлёт
    # steam_id в GetPlayerSummaries, которому нужен числовой ID64. Числовой ID64
    # резолвер пропускает без сети. Пустой steam_id НЕ резолвим — пусть validate
    # выдаст локальную ошибку «steam_id is missing» без лишнего сетевого вызова.
    # (Порядок resolve→validate отличается от boost/cards, где validate раньше.)
    if cfg.steam_id:
        try:
            cfg.steam_id = resolve_steam_id(cfg.steam_api_key, cfg.steam_id)
        except (RuntimeError, KeyError) as e:
            # KeyError — аномальный ответ ResolveVanityURL (success=1 без
            # steamid); RuntimeError — сеть/неуспех. Оба → чистый exit, не трейс.
            log.error("Не удалось определить Steam ID: %s", e)
            sys.exit(1)

    validate(cfg)

    log.info("Ваш Steam ID: %s", cfg.steam_id)
    steam_path = cfg.steam_path or find_steam_path()

    try:
        previous = _existing()
        found: set[int] = set()
        complete = True
        for name, (ids, ok) in [
            ("VDF", _read_vdf_ids(steam_path, cfg.steam_id)),
            (
                "API",
                _read_api_ids(cfg.steam_api_key, cfg.steam_id, dry_run=dry_run),
            ),
            ("CM", _read_cm_ids(steam_path, cfg.steam_id, dry_run=dry_run)),
        ]:
            ok = ok and bool(ids)
            log.info(
                "%s: %d ID, новых %d, %s",
                name,
                len(ids),
                len(set(ids) - previous - found),
                "получено" if ok else "неполные данные",
            )
            complete &= ok
            found.update(ids)
        if not found:
            log.error(
                "Ни один источник не вернул ID. Список сохранён без изменений."
            )
            sys.exit(1)

        # Читаем повторно под общей блокировкой после долгих сетевых запросов.
        with nullcontext() if dry_run else _locked(ALL_IDS_FILE.parent):
            current = _existing()
            if current != previous:
                log.warning(
                    "Список изменился во время сверки. Удаление отключено."
                )
                complete = False
            missing = current - found
            prune = allow_shrink and complete
            if missing:
                log.warning(
                    "Не найдены (%d), %s: %s",
                    len(missing),
                    "к удалению" if prune else "сохранены",
                    ", ".join(map(str, sorted(missing))),
                )
            result = found if prune else current | found
            log.info(
                "Было %d, новых %d, к удалению %d, итог %d",
                len(current),
                len(found - current),
                len(current - result),
                len(result),
            )
            if dry_run:
                log.info("Предпросмотр. Список и имена игр не изменены.")
            elif result != current:
                _atomic_write_text(
                    ALL_IDS_FILE, "".join(f"{i}\n" for i in sorted(result))
                )
                log.info("Обновлён %s", ALL_IDS_FILE)
    except (OSError, ValueError) as exc:
        log.error("Не удалось безопасно обновить библиотеку: %s", exc)
        sys.exit(1)
    if not complete:
        log.warning("Сверка неполная. Удаление отключено.")
        sys.exit(2)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Разбирает CLI-аргументы scan (вынесено из __main__ для тестируемости)."""
    parser = argparse.ArgumentParser(
        description="Сканирование библиотеки Steam → all.txt"
    )
    parser.add_argument(
        "--allow-shrink",
        action="store_true",
        help="удалить отсутствующие ID только после полной сверки всех источников",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="показать изменения без записи списка, имён игр и запроса входа",
    )
    return parser.parse_args(
        casefold_options(sys.argv[1:] if argv is None else argv)
    )


if __name__ == "__main__":
    args = _parse_args()
    main(allow_shrink=args.allow_shrink, dry_run=args.dry_run)
