"""Пагинация неофициального store search API Steam (по категориям).

Источник — store.steampowered.com/search/results/ (используется самим
сторефронтом для живого поиска; официально Valve его не документирует).
Проверено вживую (2026-07-17): count=100 — макс. размер страницы, пагинация
через start/count работает, total_count в ответе — общее число совпадений.

Вынесено из app/free_games/discovery.py (2026-09-12): чистый Store-API
примитив без free_games-специфики, переиспользуется app/demos/discovery.py
для категории Demos. Один источник правды для сетевого хардненинга —
будущий баг чинится в одном месте, а не в двух копиях.

"""

from __future__ import annotations

import http.client
import json
import logging
import re
import time
import urllib.error
import urllib.request

from .http_read import read_get

log = logging.getLogger("sam_automation")

_SEARCH_URL = "https://store.steampowered.com/search/results/"
_USER_AGENT = "Mozilla/5.0 (sam-automation)"

_APPID_RE = re.compile(r'data-ds-appid="(\d+)"')

_PAGE_DELAY = 2.0


def search_page(
    *, category1: int, start: int, count: int, maxprice_free: bool
) -> tuple[list[int], int]:
    """Одна страница store search. Возвращает (appids, total_count).

    Непроверенную страницу нельзя принимать за конец списка.
    """
    params = (
        f"query&start={start}&count={count}&category1={category1}"
        f"&supportedlang=english&json=1&infinite=1"
    )
    if maxprice_free:
        params += "&maxprice=free"
    url = f"{_SEARCH_URL}?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})

    try:
        data = json.loads(read_get(req).decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Ожидался объект JSON")
        if data.get("success", True) not in (1, True) or not isinstance(
            data.get("results_html"), str
        ):
            raise RuntimeError("Некорректный ответ витрины Steam")
        results_html = data["results_html"]
        total_count_raw = data.get("total_count")
        if not str(total_count_raw).isdigit():
            raise RuntimeError("Неизвестное число результатов витрины Steam")
        appids = [int(m) for m in _APPID_RE.findall(results_html)]
        return appids, int(str(total_count_raw))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(
            f"Не удалось получить страницу витрины Steam (start={start}, HTTP {exc.code})"
        ) from exc
    except (OSError, http.client.HTTPException, ValueError, TypeError) as exc:
        raise RuntimeError(
            f"Не удалось получить страницу витрины Steam (start={start}, {type(exc).__name__})"
        ) from exc


def collect_category(
    *,
    category1: int,
    maxprice_free: bool,
    target_count: int,
    page_size: int,
    max_pages: int,
) -> list[int]:
    """Пагинирует одну категорию до target_count кандидатов или конца/max_pages."""
    seen: set[int] = set()
    out: list[int] = []
    start = 0
    for _page in range(max_pages):
        appids, total_count = search_page(
            category1=category1,
            start=start,
            count=page_size,
            maxprice_free=maxprice_free,
        )
        if not appids:
            if start < total_count or (start and not total_count):
                raise RuntimeError("Поиск Steam оборвался до конца списка")
            break
        for appid in appids:
            if appid not in seen:
                seen.add(appid)
                out.append(appid)
        start += page_size
        if len(out) >= target_count or start >= total_count:
            break
        time.sleep(_PAGE_DELAY)
    return out
