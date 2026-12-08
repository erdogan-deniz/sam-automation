"""Комиссия маркета Steam в целых минимальных единицах валюты (B-16).

Покупатель платит сумму продавца плюс две комиссии (5 и 10 процентов).
Минимум каждой части проверяем по действующим лотам в валюте кошелька.
"""

from __future__ import annotations

from collections.abc import Iterable

from app.exceptions import SAMError

# eCurrency Steam -> минимальная комиссия в минимальных единицах валюты.
_MIN_FEE: dict[int, int] = {
    5: 83,  # RUB, резервное значение по сверке 08.12.2026
}


class UnknownCurrencyError(SAMError):
    """Минимум комиссии для валюты кошелька неизвестен — продавать нельзя."""


def min_fee(currency: int) -> int:
    try:
        return _MIN_FEE[currency]
    except KeyError:
        raise UnknownCurrencyError(
            f"нет минимальной комиссии для валюты {currency}"
        ) from None


def buyer_pays(received: int, m: int) -> int:
    """Сколько заплатит покупатель, если продавцу должно остаться received."""
    return received + max(m, received * 5 // 100) + max(m, received * 10 // 100)


def received_from_buyer(price: int, m: int) -> int:
    """Наибольшая сумма на руки продавцу, при которой покупатель платит ≤ price.

    buyer_pays строго возрастает, поэтому подходит бинарный поиск.
    """
    if price < buyer_pays(0, m):
        return 0
    lo, hi = 0, price
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if buyer_pays(mid, m) <= price:
            lo = mid
        else:
            hi = mid - 1
    return lo


def infer_minimum(samples: Iterable[tuple[int, int, int]]) -> int | None:
    """(На руки, комиссия Steam, комиссия издателя) в одной валюте за штуку."""
    minimum = None
    upper = None
    for net, steam, publisher in samples:
        if net <= 0:
            raise SAMError("Некорректная цена лота")
        for actual, percent in ((steam, 5), (publisher, 10)):
            floor = net * percent // 100
            if actual < floor or actual <= 0:
                raise SAMError("Комиссия лота не соответствует формуле Steam")
            upper = actual if upper is None else min(upper, actual)
            if actual > floor:
                if minimum is not None and minimum != actual:
                    raise SAMError("Лоты дают разные минимумы комиссии Steam")
                minimum = actual
    if minimum is not None and upper is not None and minimum > upper:
        raise SAMError("Комиссии лотов противоречат друг другу")
    return minimum
