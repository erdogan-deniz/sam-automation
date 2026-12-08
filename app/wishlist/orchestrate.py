"""Оркестрация авто-добавления каталога Steam в вишлист: discover + add фазы."""

from __future__ import annotations

import logging
from typing import Any, Literal

from app.cookies import account_token, get_web_cookies
from app.logging_setup import SEPARATOR
from app.wishlist import discovery, report, state, wishlist_api
from app.wishlist.content import ALL_TYPES

log = logging.getLogger("sam_automation")


def discover(
    *, api_key: str, steam_id: str, types: frozenset[str] = ALL_TYPES
) -> list[int]:
    """Фаза discover: universe выбранных типов минус owned/wishlisted (Web API)
    минус added/refused (state) → state.candidates_file(types)."""
    log.info(SEPARATOR)
    discovered = discovery.discover_candidates(
        api_key=api_key, steam_id=steam_id, types=types
    )
    log.info(
        "Wishlist: обнаружено кандидатов (минус owned/wishlisted): %d",
        len(discovered),
    )

    already_added = state.load_added_ids()
    already_refused = state.load_refused_ids()
    candidates = [
        a
        for a in discovered
        if a not in already_added and a not in already_refused
    ]
    state.save_candidates(candidates, types)
    log.info(
        "Кандидатов к добавлению (минус added/refused): %d", len(candidates)
    )
    return candidates


@state.batch_changes()
def add(
    *,
    steam_id: str,
    candidates: list[int] | None = None,
    retry_errors: bool = False,
    limit: int | None = None,
    interval: float = 1.0,
    types: frozenset[str] = ALL_TYPES,
) -> wishlist_api.AddResult:
    """Фаза add: добавляет pending appid по одному (resume-aware).

    Сбой веб-сессии (нет cookie вовсе, или add_pending вернул auth_fail) НЕ
    помечает appid в error.txt — это сбой сессии, не транзиент конкретного
    appid; пользователь просто перезапустит --add после восстановления
    сессии, без --retry-errors (отличие от free_games, где CM-login-failure
    метит ВСЕ pending как error — там сессия внутри cm_session() ближе к
    per-run ресурсу, не хранится между запусками).
    """
    if candidates is None:
        candidates = state.load_candidates(types)
    already_added = state.load_added_ids()
    already_refused = state.load_refused_ids()
    already_error = set() if retry_errors else state.load_error_ids()
    pending = [
        a
        for a in candidates
        if a not in already_added
        and a not in already_refused
        and a not in already_error
    ]
    if limit is not None:
        pending = pending[:limit]

    if not pending:
        log.info("Нет кандидатов к добавлению")
        return wishlist_api.AddResult()

    log.info(SEPARATOR)
    log.info("Добавление в вишлист: %d кандидатов", len(pending))

    cookies = get_web_cookies("", interactive=False)
    access_token = account_token(cookies, steam_id)
    if access_token is None:
        log.error("Steam: нет действующей веб-сессии — добавление невозможно")
        return wishlist_api.AddResult(auth_fail=True)

    def _persist(appid: int, outcome: str) -> None:
        # Инкрементально, по мере решения каждого appid — переживает жёсткий
        # килл процесса посреди прогона (см. add_pending.persist).
        if outcome == "added":
            state.mark_added(appid)
        elif outcome == "refused":
            state.mark_refused(appid)
        else:
            state.mark_error(appid)

    result = wishlist_api.add_pending(
        access_token, pending, interval=interval, persist=_persist
    )

    if result.auth_fail:
        remaining = [
            a
            for a in pending
            if a not in result.added
            and a not in result.refused
            and a not in result.error
        ]
        log.warning(
            "Wishlist: сессия истекла (401) — одна попытка обновить токен"
        )
        cookies = get_web_cookies("", interactive=False, refresh=True)
        access_token = account_token(cookies, steam_id)
        if access_token is not None:
            retry = wishlist_api.add_pending(
                access_token, remaining, interval=interval, persist=_persist
            )
            result.added.extend(retry.added)
            result.refused.extend(retry.refused)
            result.error.extend(retry.error)
            result.hit_wall = result.hit_wall or retry.hit_wall
            result.auth_fail = retry.auth_fail
        # else: остаётся auth_fail=True, remaining НЕ помечен error — resume подхватит

    return result


def run(
    *,
    do_add: bool,
    retry_errors: bool = False,
    list_only: bool,
    limit: int | None,
    interval: float,
    api_key: str,
    steam_id: str,
    cfg: Any,
    types: frozenset[str] = ALL_TYPES,
) -> int:
    """Точка входа: dry-run по умолчанию, реально добавляет только при do_add=True.

    types — типы контента из флагов CLI (B-14), по умолчанию все.
    """
    if list_only:
        listed_candidates = state.load_candidates(types)
        for appid in listed_candidates:
            print(appid)
        log.info("Кандидатов в candidates.txt: %d", len(listed_candidates))
        return 0

    status: Literal["ok", "interrupted", "error", "dry_run"] = "ok"
    candidates: list[int] = []
    result = wishlist_api.AddResult()
    try:
        candidates = discover(api_key=api_key, steam_id=steam_id, types=types)
        if do_add:
            result = add(
                steam_id=steam_id,
                candidates=candidates,
                retry_errors=retry_errors,
                limit=limit,
                interval=interval,
                types=types,
            )
    except KeyboardInterrupt:
        status = "interrupted"
        log.info("Прервано (Ctrl+C).")
    except Exception:
        status = "error"
        log.exception("Прервано ошибкой.")

    if result.auth_fail and status == "ok":
        status = "error"

    if not do_add and status == "ok":
        try:
            report.report_result(
                status="dry_run",
                added=len(candidates),
                refused=0,
                error=0,
                hit_wall=False,
                cfg=cfg,
            )
        except BaseException:
            # Отчёт — терминальный шаг: третий Ctrl+C ровно в этот момент
            # (BaseException) не должен пробрасываться из run() сырым
            # трейсбеком — статус уже честно посчитан (см. boost_playtime.py).
            log.exception("Не удалось сформировать финальный отчёт.")
        return 0

    try:
        report.report_result(
            status=status,
            added=len(result.added),
            refused=len(result.refused),
            error=len(result.error),
            hit_wall=result.hit_wall,
            cfg=cfg,
        )
    except BaseException:
        log.exception("Не удалось сформировать финальный отчёт.")

    return (
        130
        if status == "interrupted"
        else int(status == "error" or bool(result.error or result.hit_wall))
    )
