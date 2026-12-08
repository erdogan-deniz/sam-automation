"""SAM Automation — автоматическая разблокировка всех достижений Steam.

Использование:
    python scripts/achievements/farm_achievements.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

import argparse
import atexit
import logging
import time
from typing import Any

from app.cache import (
    clear_progress,
    load_done_ids,
    load_error_ids,
    load_game_names,
    load_no_achievements_ids,
    load_not_owned_ids,
    mark_done,
    mark_error_id,
    mark_no_achievements,
    mark_not_owned,
)
from app.cli import casefold_options
from app.config import load_config
from app.exceptions import (
    SAMError,
    SAMGameNotOwned,
    SAMPickerBroken,
    SAMTooManyErrors,
)
from app.game_list import load_game_ids
from app.logging_setup import SEPARATOR, centered, setup_logging
from app.notify import send_telegram, toast
from app.run_lock import acquire_run_lock, release_run_lock
from app.safety import ErrorTracker
from app.sam import (
    check_steam_running,
    close_game,
    ensure_sam,
    kill_all_sam_games,
    kill_process,
    launch_picker,
    prevent_idle_sleep,
    process_game,
)
from app.sam.session_guard import SessionLost, require_session
from app.steam import resolve_steam_id
from app.unlock_result import UnlockResult
from app.validator import validate

log = logging.getLogger("sam_automation")

# Сколько перезапусков SAM.Picker подряд без единой обработанной игры терпим,
# прежде чем остановить прогон (Picker сломан не на одной игре, а вообще).
_MAX_PICKER_BREAKS = 3


class _Picker:
    """Текущий SAM.Picker.exe: процесс, сессия и поломки подряд."""

    def __init__(self, proc: Any, session: Any) -> None:
        self.proc = proc
        self.session = session
        self.breaks_in_row = 0


class _PickerUnrecoverable(Exception):
    """SAM.Picker не восстанавливается перезапуском — прогон останавливается."""


def _fail_game(
    game_id: int,
    reason: str,
    exc: Exception,
    tracker: ErrorTracker,
    results: list[UnlockResult],
) -> None:
    """Пишет игру в error.txt и в итоги, затем считает ошибку.

    persist ПЕРЕД record_error: на N-й подряд ошибке record_error бросает
    SAMTooManyErrors, и всё, что шло бы после него, пропускается.
    """
    results.append(
        UnlockResult(game_id=game_id, skipped=True, skip_reason=reason)
    )
    mark_error_id(game_id)
    tracker.record_error(game_id, exc)


def _process_one_game(
    session,
    game_id: int,
    cfg,
    tracker: ErrorTracker,
    results: list[UnlockResult],
    name: str = "",
) -> bool:
    """Обрабатывает одну игру: открывает, разблокирует достижения, закрывает.

    Возвращает True если игра завершилась с ошибкой (SAMError или Exception).
    """
    require_session(cfg, desktop=True)
    game_app = None
    try:
        game_app = session.add_and_open_game(game_id, timeout=cfg.load_timeout)
        if name:
            log.info("APP NAME: %s", name)
        result = process_game(
            game_app,
            game_id,
            load_timeout=cfg.load_timeout,
            post_commit_delay=cfg.post_commit_delay,
            steam_path=getattr(cfg, "steam_path", ""),
        )
        require_session(cfg, desktop=True)
        results.append(result)

        # Мягкая ошибка загрузки (skip_reason="error"/"retry") — НЕ исключение,
        # но реальный провал: считаем ошибкой, иначе прогон, где все игры не
        # загрузились (Steam offline / global user / протухшие куки), ложно
        # рапортует ✅. record_success — только на честном исходе (UNLOCK / нет
        # достижений), чтобы серия таких ошибок взводила аварийный стоп.
        if result.skipped and result.skip_reason not in ("", "no achievements"):
            # persist ПЕРЕД record_error: на N-й подряд ошибке record_error
            # бросает SAMTooManyErrors, пропуская всё, что идёт ПОСЛЕ него в
            # этом блоке — тогда игра, добившая лимит, не попала бы в
            # error.txt и молча ретраилась бы следующим прогоном без следа.
            mark_error_id(game_id)
            tracker.record_error(game_id, SAMError(result.skip_reason))
            return True

        if result.rejected:
            mark_error_id(game_id)
            tracker.record_partial()
            log.warning(
                "%d: SAM отклонил достижений: %d. Игра оставлена для повтора.",
                game_id,
                len(result.rejected),
            )
            return True
        tracker.record_success()
        if result.skipped:  # skip_reason == "no achievements"
            mark_no_achievements(game_id)
        else:
            mark_done(game_id)
        return False

    except (SAMTooManyErrors, SAMPickerBroken, SessionLost):
        # SAMPickerBroken — сломан Picker, а не игра: решает
        # _process_with_recovery (перезапуск, без записи в error.txt).
        raise
    except SAMGameNotOwned as e:
        require_session(cfg, desktop=True)
        # Не ошибка и не успех: игры нет в библиотеке — в серию ошибок подряд
        # не идёт (иначе хвост all.txt из таких игр взводил аварийный стоп).
        log.info("APP STATUS: NOT OWNED — %s", e.message)
        results.append(
            UnlockResult(game_id=game_id, skipped=True, skip_reason="not owned")
        )
        mark_not_owned(game_id)
        return False
    except SAMError as e:
        require_session(cfg, desktop=True)
        reason = e.message if hasattr(e, "message") else str(e)
        log.warning("APP STATUS: ERROR — %s", reason)
        _fail_game(game_id, reason, e, tracker, results)
        return True
    except Exception as e:
        require_session(cfg, desktop=True)
        # У части исключений pywinauto (ElementNotEnabled) str() пустой.
        reason = str(e) or type(e).__name__
        log.error("APP STATUS: ERROR — %s", reason, exc_info=True)
        _fail_game(game_id, reason, e, tracker, results)
        return True
    finally:
        close_game(game_app)


def _restart_picker(picker: _Picker, cfg) -> None:
    """Убивает текущий SAM.Picker (и сирот SAM.Game) и запускает новый."""
    _teardown_picker(picker.proc)
    try:
        picker.proc, picker.session = launch_picker(
            cfg.sam_game_exe_path, launch_delay=cfg.launch_delay
        )
    except SAMError as e:
        raise _PickerUnrecoverable(f"SAM.Picker не перезапустился: {e}") from e


def _process_with_recovery(
    picker: _Picker,
    game_id: int,
    cfg,
    tracker: ErrorTracker,
    results: list[UnlockResult],
    name: str = "",
) -> None:
    """_process_one_game с перезапуском сломанного SAM.Picker.

    Picker сломался — игра не виновата: перезапуск и повтор той же игры, в
    error.txt она не идёт. Сломала Picker и на повторе — значит, ломает его
    именно она: в error.txt, Picker перезапускается для следующей игры.
    Поломка сверх _MAX_PICKER_BREAKS подряд без единой обработанной игры —
    _PickerUnrecoverable, прогон останавливается.
    """
    for attempt in (1, 2):
        try:
            _process_one_game(
                picker.session, game_id, cfg, tracker, results, name
            )
        except SAMPickerBroken as e:
            require_session(cfg, desktop=True)
            picker.breaks_in_row += 1
            # Сначала стоп: Picker сломан вообще — игру, на которой это
            # выяснилось, не обвиняем, следующий прогон повторит её.
            if picker.breaks_in_row > _MAX_PICKER_BREAKS:
                raise _PickerUnrecoverable(
                    "SAM.Picker не восстанавливается: "
                    f"{_MAX_PICKER_BREAKS} перезапуска подряд не помогли"
                ) from e
            if attempt == 2:
                reason = f"ломает SAM.Picker: {e}"
                log.warning("APP STATUS: ERROR — %s", reason)
                _fail_game(game_id, reason, e, tracker, results)
            log.warning("SAM.Picker не отвечает (%s) — перезапускаю", e)
            _restart_picker(picker, cfg)
            continue
        picker.breaks_in_row = 0
        return


def _build_parser() -> argparse.ArgumentParser:
    """CLI-флаги farm: сброс прогресса и отключение резюма."""
    parser = argparse.ArgumentParser(
        description="Разблокировка достижений Steam через SAM"
    )
    parser.add_argument(
        "--retry-errors",
        action="store_true",
        help="Повторить игры из error.txt, сохранив ошибки до нового результата",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Сбросить весь прогресс (done/error/without) и начать заново",
    )
    parser.add_argument(
        "--retry-without",
        action="store_true",
        help="Перепроверить ТОЛЬКО игры без достижений (without.txt)",
    )
    parser.add_argument(
        "--retry-done",
        action="store_true",
        help="Перепрогнать ТОЛЬКО уже разблокированные игры "
        "(unlocked.txt) — напр. если в них добавили новые достижения",
    )
    parser.add_argument(
        "--only",
        action="append",
        type=int,
        metavar="APPID",
        help="Ограничить очередь указанными ID. Флаг можно повторять",
    )
    parser.add_argument(
        "--only-errors",
        action="store_true",
        help="Взять только игры из error.txt",
    )
    parser.add_argument(
        "--preview",
        action="store_true",
        help="Показать локальную очередь без входа в Steam, запуска SAM и записи прогресса",
    )
    return parser


def _prepare_progress(args: argparse.Namespace) -> None:
    """Применяет флаги сброса прогресса до построения списка игр."""
    if args.reset:
        clear_progress()
        log.info("Сброшен весь прогресс (--reset)")


def _apply_resume_filter(
    game_ids: list[int], *, retry_errors: bool = False
) -> list[int]:
    """Исключает уже обработанные игры (done, error, without, not_owned)."""
    errors = load_error_ids()
    skip = (
        load_done_ids()
        | errors
        | load_no_achievements_ids()
        | load_not_owned_ids()
    )
    if retry_errors:
        skip -= errors
    if not skip:
        return game_ids
    before = len(game_ids)
    filtered = [gid for gid in game_ids if gid not in skip]
    skipped = before - len(filtered)
    if skipped:
        log.info(
            "Пропущено %d игр из done/error/without/not_owned (--reset "
            "чтобы начать "
            "заново, --retry-without/--retry-done для их среза)",
            skipped,
        )
    return filtered


def _select_retry_subset(
    game_ids: list[int], args: argparse.Namespace
) -> list[int]:
    """Оставляет ТОЛЬКО заранее обработанные игры, запрошенные retry-флагами.

    --retry-without → without.txt (SAM-терминал «нет достижений»); --retry-done →
    unlocked.txt. Оба флага вместе → объединение подмножеств. Порядок game_ids
    сохранён; игры вне выбранного множества отбрасываются (обычный resume-фильтр
    как раз их бы и исключил).
    """
    target: set[int] = set()
    parts: list[str] = []
    if args.retry_errors:
        target |= load_error_ids()
        parts.append("error")
    if args.retry_without:
        target |= load_no_achievements_ids()
        parts.append("without")
    if args.retry_done:
        target |= load_done_ids()
        parts.append("unlocked")
    filtered = [gid for gid in game_ids if gid in target]
    log.info(
        "retry-режим (%s): перепроверяю %d игр",
        " + ".join(parts),
        len(filtered),
    )
    return filtered


def _log_summary(results: list[UnlockResult], errors: int) -> None:
    """Выводит итоговую статистику в лог."""
    ok = [r for r in results if not r.skipped and not r.rejected]
    skipped = [r for r in results if r.skipped]
    log.info(
        "Разблокировано: %d | Пропущено: %d | Ошибок: %d",
        len(ok),
        len(skipped),
        errors,
    )
    for r in results:
        if r.rejected:
            log.warning(
                "  %d: STATUS: PARTIAL (+%d, отклонено %d)",
                r.game_id,
                r.newly_unlocked,
                len(r.rejected),
            )
        elif not r.skipped:
            log.info("  %d: STATUS: UNLOCK (+%d)", r.game_id, r.newly_unlocked)
        elif r.skip_reason == "no achievements":
            log.info("  %d: STATUS: NO ACHIEVEMENTS", r.game_id)
        elif r.skip_reason == "not owned":
            log.info("  %d: STATUS: NOT OWNED", r.game_id)
        else:
            reason = f" — {r.skip_reason}" if r.skip_reason != "error" else ""
            log.info("  %d: STATUS: ERROR%s", r.game_id, reason)


def _report_result(
    status: str, unlocked: int, errors: int, total: int, cfg
) -> int:
    """Честный финальный отчёт (лог + toast + Telegram).

    success-«✅ готово» только когда прогон дошёл до конца без ошибок. Ctrl+C
    (`interrupted`), аварийный стоп по серии ошибок (`aborted`) и наличие
    ошибок дают ⚠️ и честный текст — инвариант честного отчёта.
    """
    if status == "interrupted":
        head, ok = "прервано (Ctrl+C)", False
    elif status == "aborted":
        head, ok = "прервано (слишком много ошибок)", False
    elif status == "session_lost":
        head, ok = "прервано (потерян сеанс Steam или Windows)", False
    elif status == "picker_broken":
        head, ok = "прервано (SAM.Picker не восстанавливается)", False
    elif errors:
        head, ok = "готово с оговорками", False
    else:
        head, ok = "готово", True
    detail = f"разблокировано {unlocked}, ошибок {errors} из {total} игр"
    log.info(SEPARATOR)
    log.info("Achievements — %s. %s", head, detail)
    log.info(SEPARATOR)
    toast("SAM Automation — Achievements", f"{head}: {detail}")
    mark = "✅" if ok else "⚠️"
    send_telegram(f"{mark} Achievements — {head}: {detail}", cfg)
    if status == "interrupted":
        return 130
    return 0 if ok else 1


def _teardown_picker(proc) -> None:
    """Убивает SAM.Picker.exe + бэкстоп-свип осиротевших SAM.Game.exe.

    НИКОГДА не бросает (аналог boost_playtime.py _teardown). Вызывается из finally
    main() на ЛЮБОМ выходе. Сбой kill_process (напр. PermissionError в гонке
    терминации уже выходящего процесса) не должен пропустить ни бэкстоп, ни
    честный _log_summary/_report_result, идущие следом. Бэкстоп нужен,
    поскольку kill_process(proc) убивает только сам Picker — осиротевший
    SAM.Game.exe (напр. из сбоя подключения в picker_session.py или Ctrl+C
    во время обработки игры) иначе никогда не подчищается, конфликт с
    run-lock инвариантом (как в boost_playtime.py/cards/farm_cards.py).
    """
    try:
        kill_process(proc)
    except Exception:
        log.exception("teardown: сбой kill_process(picker)")
    try:
        kill_all_sam_games()
    except Exception:
        log.exception("teardown: сбой kill_all_sam_games")


def _queue(game_ids: list[int], args: argparse.Namespace) -> list[int]:
    """Одинаковый отбор для предпросмотра и запуска после исключений из конфига."""
    retry_subset = args.retry_without or args.retry_done
    if args.only_errors:
        errors = load_error_ids()
        game_ids = [gid for gid in game_ids if gid in errors]
    elif retry_subset and not args.reset:
        # Перепроверка заранее обработанного среза (without/done): берём только
        # его, обычный resume-фильтр (он бы их как раз исключил) не применяем.
        game_ids = _select_retry_subset(game_ids, args)
    else:
        if retry_subset:  # значит и --reset — избыточно
            log.warning(
                "--retry-without/--retry-done игнорируются: --reset и так "
                "гонит всю библиотеку заново"
            )
        game_ids = _apply_resume_filter(
            game_ids, retry_errors=args.retry_errors
        )

    if args.only:
        selected = set(args.only)
        game_ids = [gid for gid in game_ids if gid in selected]
    return game_ids


def main() -> int:
    """Точка входа: запускает цикл разблокировки достижений."""
    print()
    parser = _build_parser()
    args = parser.parse_args(casefold_options(sys.argv[1:]))
    if args.only and any(gid <= 0 for gid in args.only):
        parser.error("--only требует положительный App ID")
    if args.reset and (args.only or args.only_errors or args.preview):
        parser.error(
            "--reset сбрасывает весь прогресс и несовместим с выборкой или предпросмотром"
        )
    if args.only_errors and (
        args.retry_errors or args.retry_done or args.retry_without
    ):
        parser.error("--only-errors нельзя сочетать с --retry-*")
    if args.preview:
        ids = _queue(load_game_ids(load_config()), args)
        print(f"В локальной очереди {len(ids)} игр")
        for gid in ids:
            print(gid)
        return 0
    setup_logging(
        name="farm_achievements",
        category="achievements/farm_achievements",
    )
    try:
        acquire_run_lock("achievements/farm")
    except RuntimeError as e:
        log.error(str(e))
        sys.exit(1)
    atexit.register(release_run_lock)
    log.info("Разблокировка достижений Steam")
    log.info(SEPARATOR)
    cfg = load_config()

    # Резолвим Steam ID (vanity-имя/URL → ID64) ДО валидации: validate шлёт
    # steam_id в GetPlayerSummaries, которому нужен числовой ID64 (сырой
    # vanity даёт ложное «API key invalid»). Пустой steam_id НЕ резолвим —
    # пусть validate выдаст локальную «missing». (RA-B; порядок resolve→
    # validate выровнен со scan_library.py/boost.py/add_free_content.py/fill_wishlist.py.)
    if cfg.steam_id:
        try:
            cfg.steam_id = resolve_steam_id(cfg.steam_api_key, cfg.steam_id)
        except (RuntimeError, KeyError) as e:
            log.error("Не удалось определить Steam ID: %s", e)
            sys.exit(1)

    validate(cfg)

    if not check_steam_running():
        log.error("Steam клиент не запущен")
        sys.exit(1)
    log.info("Steam клиент запущен")
    try:
        require_session(cfg, desktop=True)
    except SessionLost as e:
        log.error("%s", e)
        sys.exit(1)

    try:
        cfg.sam_game_exe_path = ensure_sam(cfg.sam_game_exe_path)
    except RuntimeError as e:
        log.error(str(e))
        sys.exit(1)

    _prepare_progress(args)
    game_ids = load_game_ids(cfg)
    if not game_ids:
        from app.cache import ALL_IDS_FILE

        if (
            not ALL_IDS_FILE.exists()
            and not cfg.game_ids_file
            and not cfg.game_ids
        ):
            log.error(
                "all.txt не найден — запусти scan_library.py для формирования списка игр"
            )
            sys.exit(1)
        log.info("Список игр пуст (все исключены конфигом?)")
        sys.exit(0)

    game_ids = _queue(game_ids, args)
    if not game_ids and (args.only or args.only_errors):
        log.info("В выбранной очереди нет игр.")
        return 0
    if not game_ids:
        done = len(load_done_ids())
        no_ach = len(load_no_achievements_ids())
        errors = len(load_error_ids())
        log.info(
            "Все игры обработаны — done: %d, no achievements: %d, errors: %d",
            done,
            no_ach,
            errors,
        )
        sys.exit(0)

    try:
        proc, session = launch_picker(
            cfg.sam_game_exe_path, launch_delay=cfg.launch_delay
        )
    except SAMError as e:
        log.error(str(e))
        sys.exit(1)

    picker = _Picker(proc, session)
    # Счётчики итогов — ДО try: при Ctrl+C на подготовке их читает отчёт ниже.
    tracker = ErrorTracker(max_consecutive=cfg.max_consecutive_errors)
    results: list[UnlockResult] = []
    status = "ok"
    total = len(game_ids)

    # Всё после launch_picker — внутри try: исключение до цикла (B-9) иначе
    # оставляло запущенный SAM.Picker.exe висеть мимо _teardown_picker.
    try:
        # Единственный SAM-скрипт, кликающий через pywinauto — заблокированный/
        # уснувший по простою рабочий стол роняет КАЖДУЮ следующую игру (см.
        # prevent_idle_sleep docstring). Не спасает от ручного Win+L, но
        # закрывает самый реалистичный триггер многочасового прогона.
        prevent_idle_sleep()

        game_names = load_game_names()
        log.info("Игр к обработке: %d", total)
        print()

        for i, game_id in enumerate(game_ids, 1):
            name = game_names.get(game_id, "")
            header = f"[{i}/{total}]"
            log.info(centered(header))
            log.info("APP ID: %d", game_id)
            _process_with_recovery(picker, game_id, cfg, tracker, results, name)
            if i < total:
                time.sleep(cfg.between_games_delay)

    except SAMTooManyErrors:
        status = "aborted"
        log.error("Прервано. Перезапусти скрипт — продолжит с места остановки.")
    except SessionLost as e:
        status = "session_lost"
        log.error("%s Текущая игра оставлена для повтора.", e)
    except _PickerUnrecoverable as e:
        status = "picker_broken"
        log.error("%s. Перезапусти скрипт — продолжит с места остановки.", e)
    except KeyboardInterrupt:
        status = "interrupted"
        log.info(
            "Прервано (Ctrl+C). Перезапусти — продолжит с места остановки."
        )
    finally:
        _teardown_picker(picker.proc)

    print()
    log.info(SEPARATOR)
    log.info("ИТОГИ")
    _log_summary(results, tracker.total_errors)

    unlocked = sum(1 for r in results if not r.skipped and not r.rejected)
    return _report_result(status, unlocked, tracker.total_errors, total, cfg)


if __name__ == "__main__":
    raise SystemExit(main())
