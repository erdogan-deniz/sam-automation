"""Чтение личных страниц Steam Market. Изменяется только локальный журнал."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable, Iterator
from typing import Any

from app.exceptions import SAMError
from app.inventory import fees, state

log = logging.getLogger("sam_automation")
ReadPage = Callable[[str, int], str]
_SIZE = 50
_MAX_PAGES = 600
_DATA = re.compile(
    r'<script\b[^>]*\bid=["\x27]valve-ssr-data["\x27][^>]*>(.*?)</script>', re.S
)


def page_data(
    html: str, sid: str, section: str, page: int
) -> tuple[int, list[dict[str, Any]]]:
    """Проверяем аккаунт, номер страницы и полный набор строк до обработки."""
    try:
        [raw] = _DATA.findall(html)
        root = json.loads(raw)
        user = root["UserConfig"]
        if not user["logged_in"] or str(user["steamid"]) != sid:
            raise SAMError(
                "Страница маркета принадлежит другому аккаунту или вход истёк"
            )
        queries = json.loads(root["renderContext"]["queryData"])["queries"]
        key: list[Any] = (
            ["history", None]
            if section == "history"
            else ["listings", {"category": "active", "bGetAllData": True}]
        )
        key.extend([page - 1, _SIZE])
        [data] = [q["state"]["data"] for q in queries if q["queryKey"] == key]
        total, rows = data["cTotal"], data["rgItems"]
        if (
            data["eResult"] != 1
            or type(total) is not int
            or total < 0
            or not isinstance(rows, list)
            or len(rows) != min(_SIZE, max(0, total - (page - 1) * _SIZE))
        ):
            raise ValueError
        return total, rows
    except (KeyError, TypeError, ValueError, IndexError):
        raise SAMError(
            f"Неполная или неизвестная страница Steam {section} №{page}"
        ) from None


def _community(asset: dict[str, Any]) -> bool:
    return str(asset["appid"]) == "753" and str(asset["contextid"]) == "6"


def current_minimum(read: ReadPage, sid: str, currency: int) -> int:
    fallback = fees.min_fee(currency)
    _, rows = page_data(read("activelistings", 1), sid, "activelistings", 1)
    samples = []
    for row in rows:
        lot = row["listing"]
        if str(lot["steamid_lister"]) != sid:
            raise SAMError("Чужой лот в ответе Steam")
        if (
            not _community(lot["asset"])
            or int(lot["currencyid"]) != 2000 + currency
        ):
            continue
        net, steam, publisher = (
            int(lot[k])
            for k in (
                "original_price_per_unit",
                "steam_fee_per_unit",
                "publisher_fee_per_unit",
            )
        )
        if int(lot["fee_per_unit"]) != steam + publisher:
            raise SAMError("Сумма комиссий лота не совпала")
        samples.append((net, steam, publisher))
    minimum = fees.infer_minimum(samples)
    if minimum is None:
        log.warning(
            "По лотам минимум комиссии не определяется. Используется справочное значение %d коп.",
            fallback,
        )
        return fallback
    log.info(
        "Минимум каждой комиссии по %d лотам: %d коп.", len(samples), minimum
    )
    return minimum


def _pages(
    read: ReadPage, sid: str, section: str, sleep: Callable[[float], None]
) -> Iterator[list[dict[str, Any]]]:
    total = None
    seen: set[str] = set()
    for page in range(1, _MAX_PAGES + 1):
        if page > 1:
            sleep(1.4)
        count, rows = page_data(read(section, page), sid, section, page)
        if total is not None and total != count:
            raise SAMError(
                "Список лотов изменился во время сверки. Повторите запуск"
            )
        total = count
        for row in rows:
            lot_id = str(row["listing"]["listingid"])
            if not lot_id.isdecimal() or lot_id in seen:
                raise SAMError("Повторный или некорректный ID лота")
            seen.add(lot_id)
        yield rows
        if len(seen) == total:
            return
    raise SAMError(
        "Достигнут предел страниц маркета, журнал сохранён без изменений"
    )


def sync(
    read: ReadPage,
    sid: str,
    *,
    apply: bool,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    tracked = state.tracked_lots()
    previous = state.load_sold()
    if not tracked:
        log.info("Нет лотов для сверки. В журнале продаж %d", len(previous))
        return 0
    active: set[int] = set()
    sold: set[int] = set()
    for section, matched in (("activelistings", active), ("history", sold)):
        if tracked == active | sold:
            break
        for rows in _pages(read, sid, section, sleep):
            for row in rows:
                lot = row["listing"]
                asset = lot["asset"]
                if not _community(asset):
                    continue
                aid = int(asset["id"])
                if aid not in tracked:
                    continue
                if section == "history":
                    # Покупка и исчезновение лота не подтверждают продажу.
                    if row["event_type"] != 3:
                        continue
                    if int(row["purchase"]["received_amount"]) <= 0:
                        raise SAMError("Нет подтверждённой суммы продажи")
                elif str(lot["steamid_lister"]) != sid:
                    raise SAMError("Не совпадает владелец лота")
                if aid in active or aid in sold:
                    raise SAMError(
                        "Несколько лотов одного предмета. Нужна ручная сверка"
                    )
                matched.add(aid)
            if section == "history" and tracked == active | sold:
                break
    missing = tracked - active - sold
    if apply:
        state.reconcile(active, sold, tracked)
    log.info(
        "%s. Активны %d, новых продаж %d, без подтверждения %d. Всего подтверждённых продаж %d",
        "Журнал обновлён" if apply else "Предпросмотр без записи",
        len(active),
        len(sold - previous),
        len(missing),
        len(previous | sold),
    )
    if missing:
        log.warning(
            "Прежние статусы сохранены. Проверьте вручную (первые 20 ID): %s",
            sorted(missing)[:20],
        )
    return 2 if missing else 0
