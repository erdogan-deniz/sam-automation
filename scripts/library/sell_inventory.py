"""Распродажа инвентаря Steam — продать по рынку или разобрать на самоцветы (B-16).

Предметы с большим разрывом цен или заявкой без цены продавца остаются
для ручной оценки. Для остальных кандидатов сравниваем продажу и разбор.
Есть заявки — цена по самой дорогой заявке; заявок нет — по самой низкой цене
продажи, лот висит. Самоцветы дороже этой цены — предмет разбирается. По умолчанию — dry-run (только
план и суммы); реальные действия — по --sell и --grind. Лоты подтверждаются в
мобильном Steam Guard вручную. Регистр флагов не важен.

Использование:
    python scripts/library/sell_inventory.py                 # план и суммы
    python scripts/library/sell_inventory.py --list          # таблица по предметам
    python scripts/library/sell_inventory.py --sync-preview  # сверить журнал
    python scripts/library/sell_inventory.py --sync          # обновить журнал
    python scripts/library/sell_inventory.py --sell          # выставить лоты
    python scripts/library/sell_inventory.py --grind         # разобрать на самоцветы
    python scripts/library/sell_inventory.py --sell --grind --limit 20
    python scripts/library/sell_inventory.py --reset         # сбросить рабочие списки
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

import argparse
import logging

from app.cli import casefold_options, interval_seconds, nonnegative_int
from app.config import load_config
from app.exceptions import SAMError
from app.inventory import reconcile
from app.inventory.run import authenticated_http, run
from app.logging_setup import setup_logging
from app.run_lock import library_lock
from app.steam import resolve_steam_id
from app.validator import validate

log = logging.getLogger("sam_automation")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Распродажа инвентаря Steam: продать или разобрать на самоцветы"
    )
    parser.add_argument(
        "--sell",
        action="store_true",
        help="Выставить лоты (по умолчанию — dry-run, только план)",
    )
    parser.add_argument(
        "--grind",
        action="store_true",
        help="Разобрать на самоцветы (необратимо)",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="Показать план по каждому предмету и выйти",
    )
    parser.add_argument(
        "--limit",
        type=nonnegative_int,
        default=None,
        help="Потолок числа операций (выставлений и разборов) за прогон",
    )
    parser.add_argument(
        "--interval",
        type=interval_seconds,
        default=3.0,
        help="Пауза между операциями в секундах (маркет быстро отдаёт 429)",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Сбросить рабочие списки, сохранив продажи и неопределённые операции",
    )
    sync = parser.add_mutually_exclusive_group()
    sync.add_argument(
        "--sync-preview",
        action="store_true",
        help="Сверить лоты и историю Steam без записи",
    )
    sync.add_argument(
        "--sync",
        action="store_true",
        help="Сверить лоты и обновить только местный журнал",
    )
    return parser


def main() -> int:
    parser = _build_parser()
    args = parser.parse_args(casefold_options(sys.argv[1:]))
    if (args.sync or args.sync_preview) and (
        args.reset
        or args.list
        or args.sell
        or args.grind
        or args.limit is not None
    ):
        parser.error("Сверка запускается отдельно от операций с предметами")
    if args.reset and (args.list or args.sell or args.grind):
        parser.error("--reset запускается отдельно")

    with library_lock("inventory"):
        return _run(args)


def _run(args: argparse.Namespace) -> int:
    setup_logging(name="sell_inventory", category="library/sell_inventory")
    cfg = load_config()

    # Steam ID64 нужен инвентарю, GetBadges и URL профиля.
    if cfg.steam_id:
        try:
            cfg.steam_id = resolve_steam_id(cfg.steam_api_key, cfg.steam_id)
        except (RuntimeError, KeyError) as e:
            log.error("Не удалось определить Steam ID: %s", e)
            sys.exit(1)

    validate(cfg)

    if args.sync or args.sync_preview:
        try:
            http = authenticated_http(cfg.steam_id)
            return reconcile.sync(
                http.market_page, cfg.steam_id, apply=args.sync
            )
        except SAMError as exc:
            log.error("Сверка прервана: %s", exc)
            return 1
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
        ):
            log.error(
                "Сверка прервана. Проверьте вход, доступность страниц Steam и журнал. После устранения ошибки повторите запуск."
            )
            return 1

    return run(
        do_sell=args.sell,
        do_grind=args.grind,
        list_only=args.list,
        limit=args.limit,
        interval=args.interval,
        reset=args.reset,
        steam_id=cfg.steam_id,
        cfg=cfg,
    )


if __name__ == "__main__":
    raise SystemExit(main())
