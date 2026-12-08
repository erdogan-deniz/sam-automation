"""Обнаружение вселенной кандидатов Steam для вишлиста (GetAppList).

GetAppList и GetWishlist (Task 5) — оба на api.steampowered.com с типизированным
JSON-ответом: тот же хост и форма, что уже обрабатывает
app/steam/steam_api.py::_api_get (429-ретрай с Retry-After). В отличие от
app/free_games/discovery.py (store.steampowered.com, HTML results_html) здесь
реюз ЧЕРЕЗ приватный _api_get оправдан — не дублируем retry-логику ради ~10
одинаковых строк.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
import urllib.parse
from dataclasses import dataclass, field

from app.steam.steam_api import (
    BASE_URL,
    _api_get,
    _RateLimitError,
    _TransientNetworkError,
    fetch_owned_games,
)
from app.wishlist import store_progress
from app.wishlist.content import ALL_TYPES, CONTENT_TYPES, label

log = logging.getLogger("sam_automation")

_MAX_RESULTS = 50000  # максимум GetAppList/v1 на страницу
# GetItems — GET с JSON в URL: на 300 appid URL длиннее ~8 КБ и Steam
# отвечает 400 (живая проба 19.10.2026); 200 — с запасом.
_ITEMS_BATCH = 200
_ITEMS_PROGRESS_EVERY = 100  # пачек между строками прогресса в логе
# 429, не пережитый ретраем _api_get: пауза и повтор пачки. Живой прогон
# 19.10.2026 (760 пачек) ловил 429 сотню раз, до 2-й попытки из 3.
# Так же с сетевым сбоем: 17.11 и 29.11.2026 он ронял проверку на середине.
_ITEMS_COOLDOWN = 30.0
_ITEMS_COOLDOWNS = 3


def _type_params(types: frozenset[str]) -> str:
    """Фильтр типов GetAppList (B-14): include_<тип>=1 для выбранных.

    Все пять флагов явные: include_games у GetAppList по умолчанию включён.
    """
    return "".join(
        f"&include_{t}={1 if t in types else 0}" for t in CONTENT_TYPES
    )


def _fetch_universe_page(
    api_key: str,
    *,
    last_appid: int,
    types: frozenset[str] = ALL_TYPES,
    max_results: int = _MAX_RESULTS,
) -> tuple[list[int], bool, int]:
    """Одна страница GetAppList/v1 выбранных типов.

    Возвращает (appids, have_more_results, следующий last_appid).
    """
    url = (
        f"{BASE_URL}/IStoreService/GetAppList/v1/?key={api_key}"
        f"{_type_params(types)}"
        f"&max_results={max_results}&last_appid={last_appid}"
    )
    data = _api_get(url)
    resp = data.get("response", {})
    apps = resp.get("apps")
    if not isinstance(apps, list):
        raise RuntimeError("GetAppList не вернул каталог")
    appids = [int(a["appid"]) for a in apps if a.get("appid") is not None]
    have_more = bool(resp.get("have_more_results", False))
    next_last_appid = int(resp.get("last_appid", last_appid))
    return appids, have_more, next_last_appid


def discover_universe(
    api_key: str,
    *,
    types: frozenset[str] = ALL_TYPES,
    max_pages: int = 200,
) -> list[int]:
    """Пагинирует GetAppList/v1 до конца каталога выбранных типов.

    С пустым набором типов GetAppList не зовётся: со всеми include_*=0 Steam
    отдаёт весь каталог без фильтра (живая проба 19.10.2026, 332 587 appid).
    max_pages — защита от зависания, если Steam когда-либо вернёт
    have_more_results=True с незменяющимся курсором.
    """
    if not types:
        return []
    out: list[int] = []
    last_appid = 0
    for _page in range(max_pages):
        appids, have_more, cursor = _fetch_universe_page(
            api_key, last_appid=last_appid, types=types
        )
        out.extend(appids)
        if not have_more:
            return list(dict.fromkeys(out))
        if not appids or cursor <= last_appid:
            raise RuntimeError(
                "Не удалось получить следующую страницу каталога Steam"
            )
        last_appid = cursor
    raise RuntimeError("Каталог Steam не дочитан до конца")


def _get_items(url: str) -> dict:
    """_api_get с паузой _ITEMS_COOLDOWN, если 429 или сетевой сбой пережил
    его ретраи."""
    for cooldown in range(_ITEMS_COOLDOWNS):
        try:
            return _api_get(url)
        except (_RateLimitError, _TransientNetworkError) as e:
            log.warning(
                "Steam GetItems: %s не проходит — пауза %.0fс (%d/%d)",
                "429" if isinstance(e, _RateLimitError) else "сетевой сбой",
                _ITEMS_COOLDOWN,
                cooldown + 1,
                _ITEMS_COOLDOWNS,
            )
            time.sleep(_ITEMS_COOLDOWN)
    return _api_get(url)


@dataclass
class StoreFlags:
    """Что из кандидатов не идёт в вишлист по данным магазина."""

    unknown: set[int] = field(default_factory=set)
    free: set[int] = field(default_factory=set)
    coming_soon: set[int] = field(default_factory=set)
    # DLC → его игра (related_items.parent_appid, живая проба 21.10.2026);
    # нужно add_free_content.py: DLC берётся только к игре из библиотеки.
    parents: dict[int, int] = field(default_factory=dict)


def _store_batch(batch: list[int]) -> dict[int, store_progress.Item]:
    payload = {
        "ids": [{"appid": a} for a in batch],
        # Без country_code Steam отвечает пустым response (живая проба
        # 19.10.2026).
        "context": {"language": "english", "country_code": "US"},
        "data_request": {"include_release": True},
    }
    query = urllib.parse.quote(json.dumps(payload, separators=(",", ":")))
    url = f"{BASE_URL}/IStoreBrowseService/GetItems/v1/?input_json={query}"
    response = _get_items(url).get("response", {})
    items = response.get("store_items")
    if not isinstance(items, list):
        raise RuntimeError("Steam GetItems не вернул store_items")
    result: dict[int, store_progress.Item] = {}
    expected = set(batch)
    for it in items:
        if not isinstance(it, dict):
            raise RuntimeError("Повреждён ответ GetItems")
        gid = it.get("id", it.get("appid"))
        if type(gid) is not int or gid not in expected or gid in result:
            raise RuntimeError("Неожиданный или повторный ID в GetItems")
        status = it.get("success", 1)
        if status in (9, 15):  # FileNotFound / AccessDenied
            result[gid] = store_progress.Item(False, False, False, 0)
            continue
        if status != 1 or it.get("appid") != gid:
            raise RuntimeError(f"GetItems не подтвердил {gid} (код {status})")
        release = it.get("release") or {}
        parent = (it.get("related_items") or {}).get("parent_appid") or 0
        result[gid] = store_progress.Item(
            True,
            bool(it.get("is_free")),
            bool(it.get("is_coming_soon") or release.get("is_coming_soon")),
            int(parent),
        )
    if result.keys() != expected:
        raise RuntimeError(
            f"Неполный ответ GetItems ({len(result)} из {len(expected)}). Повтори проверку."
        )
    return result


def fetch_store_flags(appids: list[int], *, resume: bool = True) -> StoreFlags:
    """Возобновляет длинную сверку по ID. Для удаления всегда запрашиваем свежие данные."""
    requested = set(appids)
    try:
        with store_progress.progress(
            resume and len(requested) > _ITEMS_BATCH
        ) as db:
            items = store_progress.load(db, requested) if db is not None else {}
            if items:
                log.info(
                    "Продолжаю проверку магазина. Уже проверено %d из %d",
                    len(items),
                    len(requested),
                )
            todo = [gid for gid in dict.fromkeys(appids) if gid not in items]
            for n, start in enumerate(range(0, len(todo), _ITEMS_BATCH), 1):
                batch = _store_batch(todo[start : start + _ITEMS_BATCH])
                if db is not None:
                    store_progress.save(db, batch)
                items.update(batch)
                if n % _ITEMS_PROGRESS_EVERY == 0:
                    log.info(
                        "Steam: проверено в магазине %d из %d",
                        len(items),
                        len(requested),
                    )
            if db is not None:
                store_progress.finish(db, requested)
    except (sqlite3.Error, OSError) as exc:
        raise RuntimeError(f"Не завершена проверка магазина: {exc}") from exc
    flags = StoreFlags()
    for gid, item in items.items():
        if not item.available:
            flags.unknown.add(gid)
        if item.free:
            flags.free.add(gid)
        if item.coming:
            flags.coming_soon.add(gid)
        if item.parent:
            flags.parents[gid] = item.parent
    return flags


def fetch_wishlist_ids(steam_id: str) -> set[int]:
    """GetWishlist/v1 (keyless) → set appid. Весь список одним ответом —
    снято вживую на 24 253 позициях, пагинация читателю не требуется."""
    url = f"{BASE_URL}/IWishlistService/GetWishlist/v1/?steamid={steam_id}"
    data = _api_get(url)
    items = data.get("response", {}).get("items")
    if not isinstance(items, list) or any(
        not isinstance(it, dict) or not str(it.get("appid")).isdigit()
        for it in items
    ):
        raise RuntimeError("Steam не подтвердил содержимое вишлиста")
    return {int(it["appid"]) for it in items}


def discover_candidates(
    *, api_key: str, steam_id: str, types: frozenset[str] = ALL_TYPES
) -> list[int]:
    """Отбираем проверенные платные релизы вне библиотеки и вишлиста.

    При недоступности исходных списков прерываем поиск до замены очереди.
    """
    universe = discover_universe(api_key, types=types)
    log.info(
        "Wishlist: вселенная кандидатов (%s): %d",
        label(types),
        len(universe),
    )

    owned = {g["appid"] for g in fetch_owned_games(api_key, steam_id)}
    wishlisted = fetch_wishlist_ids(steam_id)

    candidates = [a for a in universe if a not in owned and a not in wishlisted]
    log.info(
        "Wishlist: кандидатов (минус owned=%d, wishlisted=%d): %d",
        len(owned),
        len(wishlisted),
        len(candidates),
    )

    flags = fetch_store_flags(candidates)
    if flags.unknown:
        log.warning(
            "Пропущено без подтверждения магазина: %d", len(flags.unknown)
        )
    skip = flags.free | flags.coming_soon | flags.unknown
    candidates = [a for a in candidates if a not in skip]
    log.info(
        "Wishlist: минус бесплатное (%d) и не вышедшее (%d) — кандидатов: %d",
        len(flags.free),
        len(flags.coming_soon),
        len(candidates),
    )
    return candidates
