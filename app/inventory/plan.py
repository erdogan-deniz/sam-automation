"""Правила выбора для предмета инвентаря: продать, разобрать или пропустить (B-16).

Правила отбора и проверки цены:
  * карточки — только когда значок игры собран до максимума;
  * бустер-паки не трогаем никогда;
  * разрыв от 50 ₽ при заявке не выше половины цены продавца на руки
    или заявка без цены продавца — ручная оценка до выбора операции;
  * есть заявка — цена по самой дорогой заявке; заявок нет — по самой низкой
    цене продажи, лот висит (правило 20.10.2026: и тогда сравниваем с
    самоцветами);
  * на руки по этой цене против самоцветов × на руки за мешок по заявке
    / 1000 (мешок продаётся через маркет — тоже с комиссией), самоцветы
    дороже — разбираем, иначе продаём;
  * ни заявок, ни цен продажи — лот по самой низкой цене, которая выгоднее
    разбора: на руки стоимость самоцветов + 1 (правило 22.10.2026);
  * не продаётся на маркете совсем, но разбирается — разбираем; временный
    запрет («Tradable After …») — пропуск до его конца (правило 22.10.2026);
  * при сомнении (нет данных, другая валюта) предмет пропускается.
Суммы в минимальных единицах валюты, целые.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from app.inventory import badges, fees
from app.inventory.items import Item

Action = Literal["sell_bid", "sell_ask", "grind", "skip"]

_CARD = "item_class_2"
_BOOSTER = "item_class_5"
_GEMS_PER_SACK = 1000


@dataclass(frozen=True)
class Quote:
    """Срез стакана: лучшая заявка и самая низкая цена (покупательские, gross)."""

    max_buy: int | None
    min_sell: int | None
    currency: int


@dataclass(frozen=True)
class Decision:
    action: Action
    reason: str = ""
    received: int = 0  # на руки за штуку (sell_*)
    gems: int = 0  # самоцветов за штуку (grind)


def _skip(reason: str) -> Decision:
    return Decision("skip", reason=reason)


def skip_reason(
    item: Item, badge_levels: dict[tuple[int, int], int]
) -> str | None:
    """Причина пропуска, известная без запросов к маркету; None — кандидат."""
    if item.item_class == _BOOSTER:
        return "бустер-пак не трогаем"
    if item.item_class not in {_CARD, "item_class_3", "item_class_4"}:
        return "неизвестный класс предмета"
    if not item.marketable:
        if item.trade_locked:
            return "временно не продаётся"
        if item.goo is None:
            return "не продаётся на маркете"
    if item.item_class == _CARD:
        if item.game_appid is None or item.card_border is None:
            return "карточка без игры или рамки"
        level = badge_levels.get((item.game_appid, item.card_border))
        if level is None:
            return "нет данных о значке игры"
        if not badges.is_maxed(item.card_border, level):
            return "значок игры ещё не собран"
    return None


def decide(
    item: Item,
    *,
    quote: Quote | None,
    goo_value: int | None,
    sack_bid: int | None,
    sack_currency: int,
    badge_levels: dict[tuple[int, int], int],
    m: int,
) -> Decision:
    reason = skip_reason(item, badge_levels)
    if reason is not None:
        return _skip(reason)
    if not item.marketable:
        # продать нельзя совсем: самоцветы лучше, чем ничего
        if item.amount == 1 and goo_value is not None and goo_value > 0:
            return Decision("grind", gems=goo_value)
        return _skip("не продаётся, разбор не удался")
    if quote is None:
        return _skip("нет данных рынка")
    if quote.currency != sack_currency:
        return _skip("валюта рынка не совпала с валютой кошелька")

    # Сравниваем суммы на руки до выбора между продажей и разбором.
    if quote.max_buy:
        bid = fees.received_from_buyer(quote.max_buy, m)
        if not quote.min_sell:
            return _skip(
                f"ручная оценка: заявка {bid / 100:.2f} ₽ на руки, нет цены продавца"
            )
        ask = fees.received_from_buyer(quote.min_sell, m)
        if 2 * bid <= ask and ask - bid >= 5000:
            return _skip(
                f"ручная оценка: заявка {bid / 100:.2f} ₽, "
                f"цена продавца {ask / 100:.2f} ₽ на руки"
            )

    can_grind = (
        item.goo is not None
        and item.amount == 1
        and goo_value is not None
        and goo_value > 0
    )
    gems_worth = (
        goo_value * fees.received_from_buyer(sack_bid, m) // _GEMS_PER_SACK
        if can_grind and goo_value is not None and sack_bid is not None
        else None
    )
    sale = _sale(quote, m)
    if sale is None:
        if gems_worth is None:
            return _skip("нет заявок и цен продажи")
        return Decision("sell_ask", received=gems_worth + 1)
    if gems_worth is not None and gems_worth > sale.received:
        return Decision("grind", gems=goo_value or 0)
    return sale


def _sale(quote: Quote, m: int) -> Decision | None:
    """Продажа по самой дорогой заявке; заявок нет — по самой низкой цене."""
    options: tuple[tuple[Action, int | None], ...] = (
        ("sell_bid", quote.max_buy),
        ("sell_ask", quote.min_sell),
    )
    for action, price in options:
        if price is not None:
            net = fees.received_from_buyer(price, m)
            if net > 0:
                return Decision(action, received=net)
    return None
