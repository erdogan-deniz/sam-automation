"""Lock-файл против одновременного запуска farm и boost.

Оба скрипта поднимают SAM.Game.exe и конфликтуют за Steam global user
('failed to connect to global user'), поэтому запускать их вместе нельзя.

Лок хранит `PID:create_time:name`. Сверка create_time отсекает PID-reuse
(тот же номер PID, но другой процесс), захват атомарен через O_EXCL, а release
снимает ТОЛЬКО собственный лок (не чужой).
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

import psutil

from app.id_file import _locked

log = logging.getLogger("sam_automation")

LOCK_ROOT = Path.home() / "AppData" / "Local" / "sam-automation" / "locks"
LOCK_FILE = LOCK_ROOT / "sam" / "owner"


@contextmanager
def library_lock(group: str) -> Iterator[None]:
    """Один исполнитель на очередь во всех копиях проекта этого пользователя."""
    with ExitStack() as stack:
        try:
            stack.enter_context(_locked(LOCK_ROOT / group, wait=False))
        except OSError as exc:
            raise SystemExit(
                f"Очередь {group} занята или недоступна: {exc}"
            ) from exc
        yield


# Бюджет ретраев захвата при контеншене за stale-лок: почти одновременные старты
# могут по очереди мешать друг другу снять мёртвый токен (Windows sharing-
# violation на unlink под чужим read-хендлом проглатывается). Ретрай до дедлайна
# расчищает свободный лок, вместо ложного отказа после пары попыток.
_ACQUIRE_TIMEOUT = 2.0  # сек
_ACQUIRE_BACKOFF = 0.02  # пауза между попытками (без busy-spin)

_INACCESSIBLE = "inaccessible"  # sentinel: PID жив, но create_time не прочитать


def _proc_create_time(pid: int) -> str | None:
    """create_time процесса как стабильная строка; None если PID точно мёртв.

    psutil.AccessDenied (elevation-mismatch: владелец лока запущен админом,
    опрашивающий — нет) означает, что процесс СУЩЕСТВУЕТ, но недоступен —
    это не то же самое, что "мёртв", и не должно трактоваться как таковое.
    """
    try:
        return f"{psutil.Process(pid).create_time():.3f}"
    except psutil.AccessDenied:
        return _INACCESSIBLE
    except (psutil.Error, ValueError):
        return None


def _own_token(name: str) -> str:
    pid = os.getpid()
    ctime = _proc_create_time(pid)
    if ctime is None:
        # Наш ЖИВОЙ (это мы) create_time не определился — отказ вместо
        # записи литеральной строки "None": другой инстанс сравнит свой
        # реальный ctime владельца с нашим неразрешимым токеном →
        # mismatch → сочтёт нас мёртвыми и снесёт наш живой лок.
        raise RuntimeError(
            "Не удалось определить собственный create_time процесса — "
            "run-lock ненадёжен, отказ вместо записи неразрешимого токена."
        )
    return f"{pid}:{ctime}:{name}"


def _is_live_owner(pid_str: str, ctime_str: str) -> bool:
    """Жив ли владелец лока: PID существует И его create_time совпадает.

    Совпадение create_time отсекает PID-reuse: тот же номер PID у другого
    процесса даёт другой create_time → лок считается устаревшим, а не живым.
    """
    try:
        pid = int(pid_str)
    except ValueError:
        return False
    ctime = _proc_create_time(pid)
    if ctime == _INACCESSIBLE:
        # Не можем подтвердить ни жив, ни мёртв — консервативно считаем
        # живым: ложный "жив" стоит отказа в запуске, ложный "мёртв" стоит
        # параллельного farm+boost на общем Steam global user.
        return True
    return ctime is not None and ctime == ctime_str


def _remove_stale_lock(expected: str) -> None:
    """Снимает lock ТОЛЬКО если на диске всё ещё ровно `expected` (мёртвый токен).

    Между чтением мёртвого токена в acquire_run_lock и этим unlink другой
    инстанс мог успеть создать СВОЙ живой лок. Безусловный unlink снёс бы чужой
    живой лок — оба инстанса решили бы, что владеют локом → параллельный
    farm+boost, ровно то, что лок обязан предотвращать. Compare-and-delete:
    содержимое изменилось → не трогаем, пусть повторный цикл перечитает и найдёт
    живого владельца (→ RuntimeError).
    """
    try:
        current = LOCK_FILE.read_text(encoding="utf-8")
    except OSError:
        return  # уже удалён/недоступен — нечего сносить
    if current != expected:
        return  # лок подменён (чужой захват) — не наш stale-токен
    try:
        LOCK_FILE.unlink()
    except OSError:
        pass


def acquire_run_lock(name: str) -> None:
    # Сериализуем чтение, удаление устаревшего владельца и публикацию нового.
    try:
        with _locked(LOCK_FILE.parent):
            _acquire(name)
    except OSError as exc:
        raise RuntimeError(
            f"Не удалось захватить блокировку SAM: {exc}"
        ) from exc


def _acquire(name: str) -> None:
    """Атомарно захватывает lock. Если другой farm/boost активен — RuntimeError.

    Args:
        name: имя текущего скрипта (для понятного сообщения).
    """
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    token = _own_token(name)
    deadline = time.monotonic() + _ACQUIRE_TIMEOUT
    while True:
        try:
            fd = os.open(LOCK_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            # Лок уже есть — жив ли владелец?
            try:
                raw = LOCK_FILE.read_text(encoding="utf-8")
            except OSError:
                raw = ""
            parts = raw.split(":", 2)
            pid_str, ctime_str, owner = (parts + ["", "", ""])[:3]
            if pid_str.strip() == str(
                os.getpid()
            ) and ctime_str.strip() == _proc_create_time(os.getpid()):
                # Реентрантный вызов из ТОГО ЖЕ процесса — это буквально мы,
                # а не «уже запущен кем-то другим».
                log.debug(
                    "Run-lock уже захвачен этим же процессом: %s (PID %d)",
                    name,
                    os.getpid(),
                )
                return
            if _is_live_owner(pid_str, ctime_str):
                raise RuntimeError(
                    f"Уже запущен '{owner.strip()}' (PID {pid_str.strip()}). "
                    f"farm и boost нельзя запускать одновременно — останови "
                    f"первый или дождись его завершения."
                )
            # Мёртвый/битый/PID-reuse лок — снести (только если содержимое
            # неизменно: compare-and-delete против гонки с чужим захватом) и
            # повторить атомарный захват. Снятие может транзиентно не сработать
            # (contended unlink → проглоченный sharing-violation); ретраим до
            # дедлайна, а не сдаёмся после пары попыток на СВОБОДНОМ локе.
            # RuntimeError отсюда — только при УСТОЙЧИВОЙ гонке (истёк бюджет);
            # честный отказ по живому владельцу даёт ветка выше.
            _remove_stale_lock(raw)
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    "Не удалось захватить run-lock (устойчивая гонка) — повтори."
                )
            time.sleep(_ACQUIRE_BACKOFF)
        else:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(token)
            log.debug("Run-lock захвачен: %s (PID %d)", name, os.getpid())
            return


def release_run_lock() -> None:
    with _locked(LOCK_FILE.parent):
        _release()


def _release() -> None:
    """Снимает lock ТОЛЬКО если он наш (совпадают PID и create_time).

    Чужой лок (перехваченный или созданный другим инстансом) не трогаем.
    """
    try:
        content = LOCK_FILE.read_text(encoding="utf-8")
    except OSError:
        return
    pid_str, _, rest = content.partition(":")
    ctime_str, _, _ = rest.partition(":")
    if pid_str == str(os.getpid()) and ctime_str == _proc_create_time(
        os.getpid()
    ):
        try:
            LOCK_FILE.unlink()
        except OSError:
            pass
