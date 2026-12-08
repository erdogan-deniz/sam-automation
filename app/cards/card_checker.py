"""Определение оставшихся card drops через Steam Community страницы.

Использует веб-сессию, полученную через Steam CM протокол (steam_cm.get_web_cookies),
для аутентифицированных запросов к steamcommunity.com.
"""

from __future__ import annotations

import http.client
import http.cookiejar
import logging
import re
import time
import urllib.error
import urllib.request

from .card_parsers import _BadgesPageParser, _GameCardsParser

log = logging.getLogger("sam_automation")

_COMMUNITY_BASE = "https://steamcommunity.com"
_REQUEST_DELAY = 1.0  # секунд между запросами (rate limit)
_PAGE_RETRIES = 3  # попыток на страницу при транзиентной сетевой ошибке
_PAGE_RETRY_DELAY = 2.0  # секунд между попытками одной страницы
_MAX_BADGE_PAGES = (
    40  # абсолютный предел страниц (защита от бесконечного цикла)
)


# ---------------------------------------------------------------------------
#  HTTP с куки-сессией
# ---------------------------------------------------------------------------


class _RateLimitError(RuntimeError):
    """HTTP 429 — превышен лимит запросов. Несёт Retry-After (сек), если есть."""

    def __init__(self, msg: str, retry_after: float | None = None) -> None:
        super().__init__(msg)
        self.retry_after = retry_after


class AuthError(RuntimeError):
    """HTTP 401/403 — истекли куки / нет доступа. НЕ транзиент (ретрай не лечит)."""


def _parse_retry_after(e: urllib.error.HTTPError) -> float | None:
    """Секунды из заголовка Retry-After (только числовой формат)."""
    ra = e.headers.get("Retry-After") if e.headers else None
    if ra and str(ra).strip().isdigit():
        return float(str(ra).strip())
    return None


def _make_opener(cookies: dict | None = None) -> urllib.request.OpenerDirector:
    """Создаёт urllib opener с куками Steam Community (куки опциональны)."""
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(jar)
    )
    opener.addheaders = [
        (
            "User-Agent",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36",
        ),
        ("Accept-Language", "en-US,en;q=0.9"),
    ]
    if cookies:
        from app.cookies.web_refresh import _make_cookie

        for name, value in cookies.items():
            jar.set_cookie(_make_cookie(".steamcommunity.com", name, value))
    return opener


def _fetch_page(opener: urllib.request.OpenerDirector, url: str) -> str:
    """Выполняет GET-запрос, возвращает текст страницы."""
    try:
        with opener.open(url, timeout=15) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise _RateLimitError(
                f"HTTP 429 (rate limit) при запросе {url}",
                _parse_retry_after(e),
            ) from e
        if e.code in (401, 403):
            raise AuthError(
                f"HTTP {e.code} (истекли куки / нет доступа): {url}"
            ) from e
        raise RuntimeError(f"HTTP {e.code} при запросе {url}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Ошибка подключения к {url}: {e.reason}") from e
    except (OSError, http.client.HTTPException) as e:
        # RemoteDisconnected/ConnectionReset/IncompleteRead при редиректе —
        # подклассы OSError/HTTPException, НЕ urllib URLError, поэтому шли мимо
        # верхних except и роняли весь прогон вместо штатного ретрая.
        raise RuntimeError(f"Сетевой сбой при запросе {url}: {e}") from e


def _fetch_page_with_retry(
    opener: urllib.request.OpenerDirector,
    url: str,
    retries: int = _PAGE_RETRIES,
) -> str:
    """Читает страницу с ретраями — дёрганый SSL Steam не теряет страницу."""
    for attempt in range(retries):
        try:
            return _fetch_page(opener, url)
        except AuthError:
            # Истёкшие куки / нет доступа — ретрай не поможет, пробрасываем сразу
            # (иначе 3 бессмысленные попытки маскируют auth-проблему под «связь»).
            raise
        except _RateLimitError as e:
            if attempt == retries - 1:
                raise
            wait = (
                e.retry_after
                if e.retry_after is not None
                else _PAGE_RETRY_DELAY
            )
            log.warning(
                "429 rate limit (попытка %d/%d) — жду %.0fс",
                attempt + 1,
                retries,
                wait,
            )
            time.sleep(wait)
        except RuntimeError as e:
            if attempt == retries - 1:
                raise
            log.warning(
                "Ошибка страницы (попытка %d/%d): %s — повтор",
                attempt + 1,
                retries,
                e,
            )
            time.sleep(_PAGE_RETRY_DELAY)
    raise RuntimeError("unreachable")  # для mypy: цикл всегда возвращает/кидает


# ---------------------------------------------------------------------------
#  Публичный API
# ---------------------------------------------------------------------------


def _owns_page(html: str, steam_id: str) -> bool:
    match = re.search(r"""\bg_steamID\s*=\s*["'](\d+)["']""", html)
    return match is not None and match[1] == steam_id


def fetch_games_with_card_drops(
    cookies: dict | None,
    steam_id: str,
) -> list[tuple[int, int]]:
    """Возвращает список (appid, cards_remaining) для всех игр с оставшимися дропами.

    Args:
        cookies:  веб-куки из steam_cm.get_web_cookies()
        steam_id: Steam ID 64 (17-значное число)

    Returns:
        Список кортежей (appid, cards_remaining), отсортированный по cards_remaining.
    """
    opener = _make_opener(cookies)
    results: list[tuple[int, int]] = []
    seen_games: set[int] = set()
    last_page = 1
    counts = 0
    for page in range(1, _MAX_BADGE_PAGES + 1):
        if page > 1:
            time.sleep(_REQUEST_DELAY)
        url = (
            f"{_COMMUNITY_BASE}/profiles/{steam_id}/badges/?l=english&p={page}"
        )
        html = _fetch_page_with_retry(opener, url)
        if not _owns_page(html, steam_id):
            raise AuthError("Steam не подтвердил вход в нужный аккаунт.")
        parser = _BadgesPageParser()
        parser.feed(html)
        parser.close()
        if (
            "profile_private" in html
            or "This profile is private" in html
            or "</html>" not in html.lower()
            or not parser.complete(page)
        ):
            raise RuntimeError(
                f"Страница значков {page} не подтверждена. Список неполный."
            )
        last_page = max(last_page, max(parser.pages, default=page))
        counts += parser.read_counts
        for gid, count in parser.games:
            if gid > 0 and count > 0 and gid not in seen_games:
                seen_games.add(gid)
                results.append((gid, count))
        if page == last_page:
            break
        if page + 1 not in parser.pages:
            raise RuntimeError(
                f"Нет ссылки на ожидаемую страницу значков {page + 1}."
            )
    else:
        raise RuntimeError("Достигнут предел страниц значков. Список неполный.")
    if not counts:
        raise RuntimeError("Не распознан ни один счётчик выпадения карточек.")
    results.sort(key=lambda x: x[1])
    log.info(
        "Обнаружено %d приложений библиотеки Steam с доступными картами на выпадение",
        len(results),
    )
    return results


def check_cards_remaining(
    cookies: dict | None,
    steam_id: str,
    appid: int,
) -> int:
    """Проверяет количество оставшихся card drops для одной игры.

    Args:
        cookies:  веб-куки из steam_cm.get_web_cookies()
        steam_id: Steam ID 64
        appid:    App ID игры

    Returns:
        Количество оставшихся дропов (0 = карты закончились, -1 = не удалось определить).
    """
    opener = _make_opener(cookies)
    url = f"{_COMMUNITY_BASE}/profiles/{steam_id}/gamecards/{appid}/?l=english"
    log.debug("[%d] Проверяю card drops: %s", appid, url)
    try:
        html = _fetch_page_with_retry(opener, url)
    except RuntimeError as e:
        log.warning("[%d] Ошибка при проверке card drops: %s", appid, e)
        return -1

    if not _owns_page(html, steam_id) or "</html>" not in html.lower():
        return -1
    parser = _GameCardsParser()
    parser.feed(html)
    log.debug("[%d] Cards remaining: %d", appid, parser.cards_remaining)
    return parser.cards_remaining
