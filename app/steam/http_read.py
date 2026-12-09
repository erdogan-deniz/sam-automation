"""Ограниченные повторы только для чтения Steam. URL может содержать ключ."""

from __future__ import annotations

import http.client
import logging
import time
import urllib.error
import urllib.request
from email.utils import parsedate_to_datetime

log = logging.getLogger("sam_automation")
TEMPORARY = {500, 502, 503, 504}
MAX_WAIT = 600


class RetryLater(RuntimeError):
    """Сервер запросил паузу длиннее допустимой. Повторять сейчас нельзя."""


def retry_after(exc: urllib.error.HTTPError) -> float | None:
    raw = (exc.headers.get("Retry-After", "") if exc.headers else "").strip()
    if not raw:
        return None
    if raw.isascii() and raw.isdecimal():
        return float(raw)
    try:
        return max(0.0, parsedate_to_datetime(raw).timestamp() - time.time())
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def read_get(
    request: str | urllib.request.Request,
    *,
    timeout: int = 15,
    delays: tuple[float, ...] = (30, 90, 180),
    rate_delay: float = 60,
    network_delay: float | None = None,
) -> bytes:
    if (
        isinstance(request, urllib.request.Request)
        and request.get_method() != "GET"
    ):
        raise ValueError("Повторы разрешены только для GET")
    for attempt in range(len(delays) + 1):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            code = exc.code
            if code not in TEMPORARY and code != 429:
                raise
            requested = retry_after(exc)
            if requested is not None and requested > MAX_WAIT:
                exc.close()
                raise RetryLater(
                    f"Steam HTTP {code}. Сервер просит подождать более {MAX_WAIT} с. Повтор отложен."
                ) from None
            if attempt == len(delays):
                if requested:
                    exc.close()
                    raise RetryLater(
                        f"Steam HTTP {code}. Повтор возможен через {requested:.0f} с."
                    ) from None
                raise
            exc.close()
            wait = rate_delay * 2**attempt if code == 429 else delays[attempt]
            if requested is not None:
                wait = max(wait, requested)
            reason = f"HTTP {code}"
        except http.client.InvalidURL:
            raise
        except (OSError, http.client.HTTPException) as exc:
            if attempt == len(delays):
                raise
            wait = (
                network_delay if network_delay is not None else delays[attempt]
            )
            reason = type(exc).__name__
        log.warning(
            "Steam %s. Повтор %d из %d через %.0f с",
            reason,
            attempt + 1,
            len(delays),
            wait,
        )
        time.sleep(wait)
    raise RuntimeError("Исчерпаны попытки чтения Steam")
