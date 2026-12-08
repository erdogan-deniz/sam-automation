"""Честный итоговый отчёт авто-добавления бесплатного контента (toast + Telegram).

status="ok" с hit_cap=True НИКОГДА не даёт ✅ — упор в потолок лицензий не
считается чистым успехом (инвариант честного отчёта проекта, см. другие
скрипты: cookie-ошибка/застревание не пишут success-тост).
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from app.logging_setup import SEPARATOR
from app.notify import send_telegram, toast

log = logging.getLogger("sam_automation")


def report_result(
    *,
    status: Literal["ok", "interrupted", "error", "dry_run"],
    added: int,
    refused: int,
    error: int,
    hit_cap: bool,
    session_dead: bool = False,
    stalled: bool = False,
    no_grant: bool = False,
    rate_limited: bool = False,
    deferred: int = 0,
    cfg: Any,
) -> None:
    """Честный финальный отчёт (лог + toast + Telegram).

    status: "ok" | "interrupted" | "error" | "dry_run". session_dead=True
    (CM-сессия умерла посреди прогона, add_licenses абортил вместо
    бесконечного ретрая — слепая зона аудита 2026-08-10) — тоже НЕ ✅.
    """
    if status == "dry_run":
        head, ok = "dry-run (ничего не добавлено)", True
    elif status == "interrupted":
        head, ok = "прервано (Ctrl+C)", False
    elif status == "error":
        head, ok = "прервано ошибкой", False
    elif hit_cap:
        head, ok = "упор в стену (потолок лицензий)", False
    elif session_dead:
        head, ok = "прервано: сессия Steam умерла", False
    elif stalled:
        head, ok = "прервано: Steam не отвечает", False
    elif rate_limited:
        head, ok = "прервано: Steam просит реже", False
    elif no_grant:
        head, ok = "прервано: Steam перестал выдавать", False
    elif refused or error or deferred:
        head, ok = "готово с оговорками", False
    else:
        head, ok = "готово", True

    done = "к добавлению" if status == "dry_run" else "добавлено"
    detail = f"{done} {added}, отказано {refused}, ошибок {error}"
    if deferred:
        detail += f", отложено {deferred}"
    if hit_cap:
        detail += " — дальше стена"

    log.info(SEPARATOR)
    log.info("Добавление бесплатного контента — %s. %s", head, detail)
    log.info(SEPARATOR)
    toast("SAM Automation — Free content", f"{head}: {detail}")
    mark = "✅" if ok else "⚠️"
    send_telegram(f"{mark} Free content — {head}: {detail}", cfg)
