"""Батчевый запрос бесплатных лицензий через живой Steam CM клиент.

client.request_free_license(app_ids) -> (EResult, granted_appids,
granted_packageids) — реальная сигнатура из steam/client/builtins/apps.py
установленной библиотеки (send_job_and_wait на ClientRequestFreeLicense,
таймаут 10с внутри библиотеки). Вызывается на живом клиенте из
app.steam.steam_cm.cm_session().

Классификация EResult (см. steam/enums/common.py):
  LimitExceeded (25)      — потолок лицензий аккаунта, МОЖЕТ быть
                             перманентным (комментарий в самой библиотеке) —
                             СТЕНА, стоп немедленно.
  RateLimitExceeded (84)  — временный (комментарий: "different from
                             k_EResultLimitExceeded which may be permanent").
  granted_appids is None  — API не сообщил исход (напр. EResult.Timeout — CM
                             не ответил за 10с; ЗНАЧЕНИЕ ВОЗВРАТА, не
                             исключение). Живая находка: appid с таким
                             исходом потом реально появлялись owned — сервер
                             их всё равно обрабатывал, просто не уложился в
                             ответ.
  RateLimitExceeded       — один повтор через 30с; второй подряд (без
                             ответа по существу между ними) — стоп
                             (rate_limited). Живьём 01.12.2026: бесконечный
                             повтор шёл, пока прогон не остановили вручную
                             (по лицензии раз в ~3 минуты).
  Timeout / пустой ответ  — не отказ: сервер часто выдаёт лицензию позже.
  Busy, ServiceUnavailable   Поздний ответ ловит слушатель
                             ClientRequestFreeLicenseResponse (библиотека
                             снимает jobid через 10с и теряет его). Пачка
                             делится пополам после 2 таких исходов подряд,
                             одиночный appid после 3 — в error; 10 подряд
                             по всему прогону без единого ответа — стоп
                             (stalled). Живьём 21.10.2026 без этого: 47
                             Timeout подряд на первой пачке DLC, выдано 0.
                             Молчание при растущем числе лицензий не
                             считается: Steam выдаёт и без ответа (живьём
                             30.11.2026: 10 Timeout, лицензий +7). Пачка не
                             делится; когда прирост достиг её размера, она
                             уходит в deferred.
  всё остальное           — granted_appids авторитетен независимо от
                             точного eresult (напр. DuplicateRequest на
                             частично уже выданном батче всё равно granted'ит
                             новые). Steam идёт по пачке по порядку и на
                             лимите обрывает её с тем же OK, поэтому refused —
                             только невыданный, ПОСЛЕ которого в пачке что-то
                             выдали. Хвост за последним выданным и пачка без
                             выдач — deferred: в state не пишутся, следующий
                             прогон попросит снова. Живьём 30.11.2026: после
                             RateLimitExceeded 8 ответов из 8 выдали только
                             первый appid, остальные 19 уходили в refused.txt.
                             10 таких пустых ответов подряд — стоп (no_grant).
  исключение при вызове   — error (appid из батча, транзиент — восстановим
                             --retry-errors).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger("sam_automation")

# Живая находка (не поймать юнит-тестом на фейковом клиенте): 50 давало
# систематический Timeout под реальной нагрузкой CM — 50 лицензий не
# укладывались в жёсткие 10с send_job_and_wait библиотеки, appid ложно уходил
# в error, хотя сервер их всё равно грантил (owned рос между прогонами).
# Контрольный A/B на РЕАЛЬНОМ аккаунте в одну и ту же сессию: batch_size=50 —
# Timeout за ровно 10.2с; batch_size=20 — успех за 0.3с. 20 — с большим
# запасом (33x) от границы отказа, не гадание.
BATCH_SIZE = 20

# По формулировке Valve ("different from k_EResultLimitExceeded which may be
# permanent") RateLimitExceeded временный, но держится МИНУТАМИ, а точный
# cooldown не документирован. Долбить CM всё это время нельзя (риск блокировки)
# — после одного повтора прогон заканчивается, остаток попросит следующий.
# LimitExceeded (потолок лицензий, МОЖЕТ быть перманентным) — стоп сразу.
_TRANSIENT_RETRY_DELAY = 30.0
_RATE_LIMIT_ABORT = 2  # RateLimitExceeded подряд → стоп
_BATCH_PAUSE = 1.0  # пауза между батчами — не долбить CM без нужды

# Timeout и пустой ответ «сервер занят» — ограниченно (живьём 21.10.2026:
# 47 Timeout подряд без предела, выдано 0, прогон остановлен вручную).
_EMPTY_TRANSIENT = frozenset(
    {"Timeout", "Busy", "ServiceUnavailable", "TryAnotherCM"}
)
_SPLIT_AFTER_TIMEOUTS = 2  # пачка > 1 appid делится пополам
_SINGLE_GIVE_UP_TIMEOUTS = 3  # одиночный appid → error (--retry-errors)
_STALL_ABORT_TIMEOUTS = 10  # подряд по всему прогону без ответа → стоп
_NO_GRANT_ABORT = 10  # ответов подряд без единой выдачи → стоп


@dataclass
class AddResult:
    """Итог одного прогона добавления лицензий."""

    added: list[int] = field(default_factory=list)
    refused: list[int] = field(default_factory=list)
    error: list[int] = field(default_factory=list)
    deferred: list[int] = field(default_factory=list)  # не выданы и не отказаны
    hit_cap: bool = False
    session_dead: bool = False
    stalled: bool = False  # Steam не ответил на _STALL_ABORT_TIMEOUTS подряд
    no_grant: bool = False  # _NO_GRANT_ABORT ответов подряд без выдачи
    rate_limited: bool = False  # Steam повторил «слишком часто»

    def exit_code(self, status: str) -> int:
        """Явный отказ завершает обработку ID. Отложенные ID требуют продолжения."""
        if status == "interrupted":
            return 130
        if status == "error" or self.error or self.session_dead or self.stalled:
            return 1
        if self.hit_cap or self.no_grant or self.rate_limited or self.deferred:
            return 2
        return 0


@dataclass
class _BatchOutcome:
    added: list[int] = field(default_factory=list)
    refused: list[int] = field(default_factory=list)
    error: list[int] = field(default_factory=list)
    deferred: list[int] = field(default_factory=list)
    hit_cap: bool = False
    session_dead: bool = False
    stalled: bool = False
    no_grant: bool = False
    rate_limited: bool = False

    @property
    def stop(self) -> bool:
        return (
            self.hit_cap
            or self.session_dead
            or self.stalled
            or self.no_grant
            or self.rate_limited
        )

    def merge(self, other: _BatchOutcome) -> None:
        self.added += other.added
        self.refused += other.refused
        self.error += other.error
        self.deferred += other.deferred
        self.no_grant |= other.no_grant
        self.rate_limited |= other.rate_limited
        self.hit_cap |= other.hit_cap
        self.session_dead |= other.session_dead
        self.stalled |= other.stalled


def _batches(appids: list[int], size: int) -> list[list[int]]:
    return [appids[i : i + size] for i in range(0, len(appids), size)]


Journal = Callable[..., None]  # journal(event, **fields), см. journal.py


def _no_journal(_event: str, **_fields: object) -> None:
    pass


def _license_count(client: Any) -> int:
    return len(getattr(client, "licenses", None) or {})


def _name(eresult: Any) -> str:
    return str(getattr(eresult, "name", eresult))


def _ids(granted_appids: Any) -> list[int] | None:
    if granted_appids is None:
        return None
    return [int(a) for a in granted_appids]


def _sleep(client: Any, seconds: float) -> None:
    """Пауза через client.sleep (gevent): time.sleep замораживает CM-клиент —
    входящие ответы не читаются, heartbeat не уходит."""
    sleep = getattr(client, "sleep", None)
    (sleep or time.sleep)(seconds)


class _LateGrants:
    """Собирает granted_appids из ВСЕХ ответов ClientRequestFreeLicense.

    send_job_and_wait ждёт ответ по jobid 10с и снимает ожидание: ответ,
    пришедший позже, библиотека молча выбрасывает. Слушатель на сам EMsg
    ловит и такие.
    """

    def __init__(self, client: Any, journal: Journal = _no_journal) -> None:
        self._client = client
        self._journal = journal
        self.granted: set[int] = set()
        self._subscribed: list[tuple[Any, Callable[[Any], None]]] = []
        if hasattr(client, "on"):
            from steam.enums.emsg import EMsg

            self._subscribed = [
                (EMsg.ClientRequestFreeLicenseResponse, self._on_response),
                # Причину обрыва Steam сообщает только этим сообщением.
                (EMsg.ClientLoggedOff, self._on_logoff),
            ]
            for emsg, handler in self._subscribed:
                client.on(emsg, handler)

    def _on_response(self, msg: Any) -> None:
        body = getattr(msg, "body", None)
        granted = _ids(getattr(body, "granted_appids", None) or [])
        self.granted.update(granted or [])
        code = getattr(body, "eresult", None)
        if code is not None:
            from steam.enums import EResult

            code = _name(EResult(code))
        self._journal(
            "response",
            result=code,
            granted=granted,
            licenses=_license_count(self._client) or None,
        )

    def _on_logoff(self, msg: Any) -> None:
        from steam.enums import EResult

        code = getattr(getattr(msg, "body", None), "eresult", None)
        reason = None if code is None else _name(EResult(code))
        log.warning("Steam CM: Steam завершил сессию (%s)", reason)
        self._journal("logoff", result=reason)

    def take(self, batch: list[int]) -> list[int]:
        return [a for a in batch if a in self.granted]

    def close(self) -> None:
        for emsg, handler in self._subscribed:
            self._client.remove_listener(emsg, handler)


class _Run:
    """Состояние прогона: silent — запросы подряд без ответа (сбрасывается
    любым ответом и ростом лицензий), barren — ответы подряд без выдачи
    (сбрасывается любой выдачей), limited — RateLimitExceeded подряд
    (сбрасывается ответом по существу), seen — сколько лицензий уже видели."""

    def __init__(self, journal: Journal = _no_journal) -> None:
        self.steam_path = ""
        self.persist: Callable[[int, str], None] | None = None
        self.confirmed: set[int] = set()
        self.saved: set[int] = set()
        self.silent = 0
        self.barren = 0
        self.limited = 0
        self.seen = 0
        self.journal = journal

    def gain(self, client: Any) -> int:
        """На сколько выросло число лицензий с прошлой проверки."""
        count = _license_count(client)
        delta = max(count - self.seen, 0)
        self.seen += delta
        return delta


def _is_silent(eresult: Any, granted_appids: Any) -> bool:
    """Ответа по существу нет: Timeout (None) или пустой «сервер занят»."""
    if granted_appids is None:
        return True
    return (
        not granted_appids and getattr(eresult, "name", "") in _EMPTY_TRANSIENT
    )


def _reconcile(
    run: _Run, packages: set[int], batch: list[int], out: _BatchOutcome
) -> list[int]:
    """После таймаута сверяем конкретные ID. Один прирост счётчика ничего не подтверждает."""
    from app.steam.packageinfo import expand_packages_with_status

    try:
        apps, complete = expand_packages_with_status(run.steam_path, packages)
    except Exception as exc:
        log.warning("Не удалось сверить новые пакеты (%s)", type(exc).__name__)
        apps, complete = [], False
    run.confirmed.update(apps)
    matched = [a for a in batch if a in run.confirmed]
    remaining = [a for a in batch if a not in run.confirmed]
    run.journal(
        "reconcile",
        packages=len(packages),
        confirmed=matched,
        complete=complete,
    )
    log.info(
        "Steam CM: после пропущенного ответа подтверждено по пакетам %d из %d",
        len(matched),
        len(batch),
    )
    out.added.extend(matched)
    if run.persist:
        for gid in matched:
            run.persist(gid, "added")
            run.saved.add(gid)
    if not complete or not matched:
        log.warning(
            "Не удалось полностью сопоставить выдачу. Отложено %d",
            len(remaining),
        )
        out.deferred.extend(remaining)
        return []
    return remaining


def _request_batch_with_backoff(
    client: Any,
    batch: list[int],
    eresult_cls: Any,
    late: _LateGrants | None = None,
    run: _Run | None = None,
) -> _BatchOutcome:
    """Один батч до окончательного исхода (см. классификацию в docstring модуля)."""
    late = late if late is not None else _LateGrants(object())
    run = run if run is not None else _Run()
    out = _BatchOutcome()
    silent = 0
    unanswered_gain = 0  # лицензий прибавилось, пока по пачке не отвечали
    if run.confirmed:
        # Новый пакет мог содержать также приложение из следующей пачки.
        out.added.extend(a for a in batch if a in run.confirmed)
        if out.added:
            run.journal(
                "confirmed_from_previous_package", confirmed=list(out.added)
            )
        batch = [a for a in batch if a not in run.confirmed]
        if not batch:
            return out
    while True:
        before_packages = (
            set(getattr(client, "licenses", None) or ())
            if run.steam_path
            else set()
        )
        started = time.monotonic()
        try:
            eresult, granted_appids, _granted_packageids = (
                client.request_free_license(batch)
            )
        except Exception as e:
            from app.redaction import redact

            detail = redact(str(e))
            log.warning("Steam CM: request_free_license упал: %s", detail)
            run.journal(
                "request", asked=list(batch), result=f"exception: {detail}"
            )
            out.error += batch
            return out
        run.journal(
            "request",
            asked=list(batch),
            result=_name(eresult),
            granted=_ids(granted_appids),
            sec=round(time.monotonic() - started, 2),
            licenses=_license_count(client) or None,
        )

        if eresult == eresult_cls.LimitExceeded:
            out.added += late.take(batch)
            out.hit_cap = True
            return out

        rate_limited = eresult == eresult_cls.RateLimitExceeded
        if rate_limited or _is_silent(eresult, granted_appids):
            # Мёртвая CM-сессия (сон ноутбука, роуминг WiFi, вход с другого
            # устройства): client.send() тихо отбрасывает сообщение, каждый
            # вызов даёт тот же Timeout — честный abort вместо hang.
            if not getattr(client, "connected", True):
                log.error(
                    "Steam CM: сессия умерла (client.connected=False) — "
                    "дальнейшие попытки бессмысленны, стоп"
                )
                out.added += late.take(batch)
                out.session_dead = True
                return out
            if rate_limited:
                run.limited += 1
                if run.limited >= _RATE_LIMIT_ABORT:
                    got = late.take(batch)
                    out.added += got
                    log.error(
                        "Steam CM: RateLimitExceeded %d раза подряд — стоп",
                        run.limited,
                    )
                    out.rate_limited = True
                    return out
            log.warning(
                "Steam CM: %s — жду %.0fс и пробую снова",
                getattr(eresult, "name", eresult),
                _TRANSIENT_RETRY_DELAY,
            )
            _sleep(client, _TRANSIENT_RETRY_DELAY)
            got = late.take(batch)
            if got:
                log.info("Steam CM: поздний ответ — выдано %s", got)
                out.added += got
                run.barren = 0
                batch = [a for a in batch if a not in got]
                if not batch:
                    return out
            gain = run.gain(client)
            if run.steam_path:
                packages = (
                    set(getattr(client, "licenses", None) or ())
                    - before_packages
                )
                if packages:
                    batch = _reconcile(run, packages, batch, out)
                    if not batch:
                        run.silent = run.barren = 0
                        return out
                    silent = run.silent = run.barren = 0
                    continue
            if rate_limited:
                run.silent = 0
                continue
            if gain:
                silent = run.silent = run.barren = 0
                unanswered_gain += gain
                if unanswered_gain < len(batch):
                    continue
                log.info(
                    "Steam CM: лицензий +%d без ответа — пачка отложена",
                    unanswered_gain,
                )
                out.deferred += batch
                return out
            silent += 1
            run.silent += 1
            if run.silent >= _STALL_ABORT_TIMEOUTS:
                log.error(
                    "Steam CM: нет ответа на %d запросов подряд — стоп",
                    run.silent,
                )
                out.stalled = True
                return out
            if len(batch) > 1 and silent >= _SPLIT_AFTER_TIMEOUTS:
                mid = len(batch) // 2
                log.info(
                    "Steam CM: делю пачку %d → %d + %d",
                    len(batch),
                    mid,
                    len(batch) - mid,
                )
                for half in (batch[:mid], batch[mid:]):
                    part = _request_batch_with_backoff(
                        client, half, eresult_cls, late, run
                    )
                    out.merge(part)
                    if part.stop:
                        break
                return out
            if len(batch) == 1 and silent >= _SINGLE_GIVE_UP_TIMEOUTS:
                log.warning("Steam CM: нет ответа по %s — в error", batch)
                out.error += batch
                return out
            continue

        run.silent = run.limited = 0
        run.gain(client)
        granted = {int(a) for a in granted_appids} | set(late.take(batch))
        _settle(batch, granted, eresult, out)
        run.barren = 0 if granted.intersection(batch) else run.barren + 1
        if run.barren >= _NO_GRANT_ABORT:
            log.error(
                "Steam CM: %d ответов подряд без выдачи — стоп", run.barren
            )
            out.no_grant = True
        return out


def _settle(
    batch: list[int], granted: set[int], eresult: Any, out: _BatchOutcome
) -> None:
    """Раскладывает пачку по ответу: added / refused / deferred."""
    last = max((i for i, a in enumerate(batch) if a in granted), default=-1)
    refused = [a for a in batch[: last + 1] if a not in granted]
    deferred = [a for a in batch[last + 1 :] if a not in granted]
    if refused:
        log.info(
            "Steam CM: отказано в лицензии (%s): %s",
            getattr(eresult, "name", eresult),
            refused,
        )
    if deferred:
        log.info(
            "Steam CM: не выдано и не отказано (%s) — отложено %d",
            getattr(eresult, "name", eresult),
            len(deferred),
        )
    out.added += sorted(a for a in granted if a in batch)
    out.refused += refused
    out.deferred += deferred


def add_licenses(
    client: Any,
    appids: list[int],
    *,
    batch_size: int = BATCH_SIZE,
    steam_path: str = "",
    persist: Callable[[int, str], None] | None = None,
    journal: Journal = _no_journal,
) -> AddResult:
    """Запрашивает бесплатные лицензии батчами на живом CM-клиенте.

    Останавливается немедленно при EResult.LimitExceeded (потолок аккаунта —
    hit_cap=True, оставшиеся батчи НЕ запрашиваются) и при обнаруженной
    мёртвой CM-сессии (session_dead=True, тот же немедленный стоп — см.
    _request_batch_with_backoff), и когда Steam молчит
    _STALL_ABORT_TIMEOUTS запросов подряд (stalled=True) или отвечает без
    выдачи _NO_GRANT_ABORT раз подряд (no_grant=True), и на втором подряд
    RateLimitExceeded (rate_limited=True; после первого — повтор через 30с).
    Timeout — ограниченно, с делением пачки и сбором поздних ответов
    (см. docstring модуля). Прочие ответы раскладывает _settle: refused —
    лишь пропущенный перед выданным, остальное невыданное — deferred.
    Исключение при вызове — error (appid из батча, транзиент — восстановим
    --retry-errors).

    journal (опционально) получает события для замера лимита, см.
    app/free_games/journal.py.

    persist (опционально) вызывается СРАЗУ по каждому решённому appid батча
    ("added"/"refused"/"error"), ДО перехода к следующему батчу. Живая
    находка (аудит 2026-08-10): AddResult копился в памяти и персистился
    ОДНИМ батчем ПОСЛЕ полного возврата этой функции — KeyboardInterrupt/
    жёсткий килл во время многоминутных повторов НАСОВСЕМ терял уже
    выданные Steam лицензии предыдущих батчей. Тот же паттерн, что в
    app.wishlist.wishlist_api.add_pending.
    """
    from steam.enums import EResult

    result = AddResult()
    batches = _batches(appids, batch_size)
    late = _LateGrants(client, journal)
    run = _Run(journal)
    run.steam_path = steam_path
    run.persist = persist
    before = run.seen = _license_count(client)
    journal("start", pending=len(appids), licenses=before)
    finished = False
    try:
        _add_batches(client, batches, EResult, late, run, result, persist)
        finished = True
    finally:
        late.close()
        # При обрыве библиотека очищает client.licenses — берём последнее
        # виденное.
        after = max(_license_count(client), run.seen)
        log.info(
            "Steam CM: лицензий на аккаунте было %d, стало %d (+%d)",
            before,
            after,
            after - before,
        )
        journal(
            "end",
            stop=_stop_reason(result) if finished else "interrupted",
            added=len(result.added),
            refused=len(result.refused),
            deferred=len(result.deferred),
            error=len(result.error),
            licenses=after,
        )
    return result


def _stop_reason(result: AddResult) -> str:
    reasons = ("hit_cap", "session_dead", "stalled", "no_grant")
    for reason in (*reasons, "rate_limited"):
        if getattr(result, reason):
            return reason
    return "done"


def _add_batches(
    client: Any,
    batches: list[list[int]],
    eresult_cls: Any,
    late: _LateGrants,
    run: _Run,
    result: AddResult,
    persist: Callable[[int, str], None] | None,
) -> None:
    for i, batch in enumerate(batches):
        outcome = _request_batch_with_backoff(
            client, batch, eresult_cls, late, run
        )
        # выданное до стопа (поздние ответы) тоже сохраняется
        if persist is not None:
            for appid in outcome.added:
                if appid not in run.saved:
                    persist(appid, "added")
            for appid in outcome.refused:
                persist(appid, "refused")
            for appid in outcome.error:
                persist(appid, "error")
        result.added.extend(outcome.added)
        result.refused.extend(outcome.refused)
        result.error.extend(outcome.error)
        result.deferred.extend(outcome.deferred)
        if outcome.hit_cap:
            result.hit_cap = True
            log.warning(
                "Steam CM: потолок free-лицензий аккаунта (LimitExceeded) — "
                "стоп. Добавлено в этом прогоне: %d",
                len(result.added),
            )
            break
        if outcome.session_dead:
            result.session_dead = True
            log.error(
                "Steam CM: сессия умерла посреди прогона — стоп. "
                "Добавлено в этом прогоне: %d",
                len(result.added),
            )
            break
        if outcome.stalled:
            result.stalled = True
            log.error(
                "Steam CM: Steam не отвечает — стоп. Добавлено в этом "
                "прогоне: %d",
                len(result.added),
            )
            break
        if outcome.no_grant:
            result.no_grant = True
            log.error(
                "Steam CM: Steam перестал выдавать (вероятно, лимит) — стоп. "
                "Добавлено в этом прогоне: %d",
                len(result.added),
            )
            break
        if outcome.rate_limited:
            result.rate_limited = True
            log.error(
                "Steam CM: Steam просит реже — стоп. Добавлено в этом "
                "прогоне: %d",
                len(result.added),
            )
            break
        if i < len(batches) - 1:
            _sleep(client, _BATCH_PAUSE)
