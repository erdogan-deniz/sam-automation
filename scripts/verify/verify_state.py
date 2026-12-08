"""Сверяет записи о добавлениях со Steam без изменения библиотеки.

Обычный запуск читает Web API. Флаг --licenses дополнительно сверяет
лицензии через сохранённый вход Steam CM и локальный packageinfo.vdf.
Отсутствие игры в этих источниках не доказывает потерю лицензии.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

import logging

from app.config import load_config
from app.demos import state as demos_state
from app.free_games import state as free_games_state
from app.id_file import _read_ids_strict
from app.logging_setup import SEPARATOR, setup_logging
from app.run_lock import library_lock
from app.steam import (
    cm_session,
    fetch_owned_games,
    find_steam_path,
    resolve_steam_id,
)
from app.steam.packageinfo import expand_packages_to_apps
from app.validator import validate
from app.wishlist import state as wishlist_state
from app.wishlist.discovery import fetch_wishlist_ids

log = logging.getLogger("sam_automation")


def _license_ids(steam_id: str, steam_path: str) -> set[int]:
    path = steam_path or find_steam_path()
    if not path or not (Path(path) / "appcache" / "packageinfo.vdf").is_file():
        raise RuntimeError("Нет локального packageinfo.vdf")
    with library_lock("licenses"), cm_session(token_only=True) as client:
        if client is None or str(client.steam_id) != steam_id:
            raise RuntimeError(
                "Нет сохранённой сессии Steam CM нужного аккаунта"
            )
        packages = set(client.licenses)
        if not packages:
            raise RuntimeError("Steam CM не вернул лицензии")
    return set(expand_packages_to_apps(path, packages))


def _report(label: str, ids: set[int], source: set[int], message: str) -> int:
    missing = sorted(ids - source)
    log.info(
        "%s: подтверждено %d из %d", label, len(ids) - len(missing), len(ids)
    )
    if missing:
        log.warning(
            "%s: %d. Первые 20 AppID: %s", message, len(missing), missing[:20]
        )
        log.debug("%s: %s", label, missing)
    return len(missing)


def verify(key: str, sid: str, steam_path: str, *, licenses: bool) -> int:
    incomplete = False
    mismatch = False
    groups = {}
    for label, path in (
        ("Бесплатный контент", free_games_state.ADDED_FILE),
        ("Демо", demos_state.ADDED_FILE),
    ):
        try:
            groups[label] = _read_ids_strict(path, reject_invalid=True)
        except (OSError, ValueError):
            log.error("Не удалось прочитать историю: %s", label)
            incomplete = True
    try:
        recorded = wishlist_state.load_added_ids()
    except (OSError, ValueError):
        log.error("Не удалось прочитать историю вишлиста")
        recorded = set()
        incomplete = True
    confirmed: set[int] = set()
    if any(groups.values()) or recorded:
        try:
            confirmed.update(
                int(g["appid"]) for g in fetch_owned_games(key, sid)
            )
        except Exception as exc:
            log.error(
                "Не удалось проверить библиотеку через Web API (%s)",
                type(exc).__name__,
            )
            incomplete = True
        if licenses:
            try:
                confirmed.update(_license_ids(sid, steam_path))
            except (Exception, SystemExit) as exc:
                log.error(
                    "Не удалось проверить лицензии Steam CM (%s)",
                    type(exc).__name__,
                )
                incomplete = True
        for label, ids in groups.items():
            if _report(
                label, ids, confirmed, "Право на контент не подтверждено"
            ):
                incomplete = True
        if incomplete and not licenses:
            log.info(
                "Для дополнительной сверки запустите verify_state.py --licenses"
            )
    if recorded:
        try:
            live = fetch_wishlist_ids(sid)
            absent = recorded - live
            unresolved = sorted(absent - confirmed)
            log.info(
                "Вишлист: из %d записей в списке %d, вне списка с лицензией %d, без подтверждения %d",
                len(recorded),
                len(recorded) - len(absent),
                len(absent) - len(unresolved),
                len(unresolved),
            )
            mismatch = bool(unresolved)
            if mismatch:
                log.warning(
                    "Требуют сверки (первые 20 AppID): %s", unresolved[:20]
                )
                log.debug(
                    "Все неподтверждённые позиции вишлиста: %s", unresolved
                )
        except Exception as exc:
            log.error("Не удалось проверить вишлист (%s)", type(exc).__name__)
            incomplete = True
    if incomplete:
        log.warning(
            "Сверка НЕ ЗАВЕРШЕНА. Неподтверждённые лицензии могли не попасть в ответы Steam."
        )
    if mismatch:
        log.warning(
            "Для части записей нет подтверждения ни в вишлисте, ни в библиотеке."
        )
        return 1
    if incomplete:
        return 2
    log.info("Все записи найдены в соответствующем списке или библиотеке.")
    return 0


def main(*, licenses: bool = False) -> None:
    setup_logging(name="verify_state", category="verify/verify_state")
    log.info("Сверка bookkeeping с реальным состоянием Steam")
    log.info(SEPARATOR)
    cfg = load_config()

    if cfg.steam_id:
        try:
            cfg.steam_id = resolve_steam_id(cfg.steam_api_key, cfg.steam_id)
        except (RuntimeError, KeyError) as e:
            log.error("Не удалось определить Steam ID: %s", e)
            sys.exit(1)

    validate(cfg)

    code = verify(
        cfg.steam_api_key, cfg.steam_id, cfg.steam_path, licenses=licenses
    )
    if code:
        sys.exit(code)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--licenses",
        action="store_true",
        help="Дополнительно проверить пакеты через сохранённую сессию Steam CM",
    )
    main(licenses=parser.parse_args().licenses)
