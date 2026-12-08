"""Тесты батчевого добавления бесплатных лицензий (app/free_games/licenses.py)."""

from __future__ import annotations

import os

os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")

import pytest  # noqa: E402
from steam.enums import EResult  # noqa: E402

from app.free_games import licenses  # noqa: E402


class _FakeClient:
    """Двойник SteamClient.request_free_license — очередь ответов по батчам."""

    def __init__(self, responses: list[tuple]) -> None:
        self._responses = list(responses)
        self.calls: list[list[int]] = []

    def request_free_license(self, app_ids):
        self.calls.append(list(app_ids))
        return self._responses.pop(0)


def test_add_licenses_single_batch_all_granted():
    client = _FakeClient([(EResult.OK, [1, 2, 3], [])])
    result = licenses.add_licenses(client, [1, 2, 3], batch_size=50)
    assert result.added == [1, 2, 3]
    assert result.refused == []
    assert result.error == []
    assert result.hit_cap is False
    assert client.calls == [[1, 2, 3]]


def test_skipped_before_a_granted_one_is_refused():
    # Steam идёт по пачке по порядку: раз следующий выдан, пропущенный
    # перед ним рассмотрен и отклонён.
    client = _FakeClient([(EResult.OK, [3], [])])
    result = licenses.add_licenses(client, [1, 2, 3], batch_size=50)
    assert result.added == [3]
    assert result.refused == [1, 2]
    assert result.deferred == []


# Живьём 30.11.2026: после RateLimitExceeded 8 ответов OK из 8 выдали только
# первый appid пачки; остальные 19 уходили в refused.txt (295 демо).


def test_tail_after_last_granted_is_deferred_not_refused():
    client = _FakeClient([(EResult.OK, [1], [])])
    persisted: list[tuple[int, str]] = []
    result = licenses.add_licenses(
        client,
        [1, 2, 3],
        batch_size=50,
        persist=lambda a, o: persisted.append((a, o)),
    )
    assert result.added == [1]
    assert result.refused == []
    assert result.deferred == [2, 3]
    assert persisted == [(1, "added")]


def test_ok_with_nothing_granted_refuses_nobody(monkeypatch):
    monkeypatch.setattr(licenses.time, "sleep", lambda *_a: None)
    client = _FakeClient([(EResult.OK, [], []), (EResult.OK, [3, 4], [])])
    result = licenses.add_licenses(client, [1, 2, 3, 4], batch_size=2)
    assert result.refused == []
    assert result.deferred == [1, 2]
    assert result.added == [3, 4]
    assert result.no_grant is False


def test_run_stops_when_steam_keeps_granting_nothing(monkeypatch):
    monkeypatch.setattr(licenses.time, "sleep", lambda *_a: None)
    client = _FakeClient([(EResult.OK, [], [])] * 100)
    result = licenses.add_licenses(client, list(range(1, 101)), batch_size=2)
    assert result.no_grant is True
    assert len(client.calls) == licenses._NO_GRANT_ABORT
    assert result.refused == []


def test_any_grant_resets_the_no_grant_counter(monkeypatch):
    monkeypatch.setattr(licenses.time, "sleep", lambda *_a: None)
    empty = [(EResult.OK, [], [])] * (licenses._NO_GRANT_ABORT - 1)
    responses = [*empty, (EResult.OK, [19], []), *empty]
    client = _FakeClient(responses)
    result = licenses.add_licenses(
        client, list(range(1, len(responses) * 2 + 1)), batch_size=2
    )
    assert result.no_grant is False
    assert len(client.calls) == len(responses)


def test_add_licenses_multiple_batches(monkeypatch):
    monkeypatch.setattr(licenses.time, "sleep", lambda *_a: None)
    client = _FakeClient([(EResult.OK, [1, 2], []), (EResult.OK, [3, 4], [])])
    result = licenses.add_licenses(client, [1, 2, 3, 4], batch_size=2)
    assert result.added == [1, 2, 3, 4]
    assert client.calls == [[1, 2], [3, 4]]


# ── add_licenses: persist-callback (крэш-safety, аудит 2026-08-10 №1) ──────
# Живая находка: AddResult копился в памяти и персистился ОДНИМ батчем ПОСЛЕ
# полного возврата add_licenses() — KeyboardInterrupt/жёсткий килл во время
# многоминутных повторов НАСОВСЕМ терял уже выданные Steam лицензии
# предыдущих батчей (appid реально получен, а added.txt — нет). persist
# зовётся сразу по каждому решённому appid батча, ДО перехода к следующему.
# Тот же паттерн, что в app.wishlist.wishlist_api.add_pending.


def test_add_licenses_calls_persist_per_batch_incrementally(monkeypatch):
    monkeypatch.setattr(licenses.time, "sleep", lambda *_a: None)
    client = _FakeClient([(EResult.OK, [1, 2], []), (EResult.OK, [4], [])])
    calls: list[tuple[int, str]] = []
    licenses.add_licenses(
        client,
        [1, 2, 3, 4],
        batch_size=2,
        persist=lambda appid, outcome: calls.append((appid, outcome)),
    )
    assert calls == [
        (1, "added"),
        (2, "added"),
        (4, "added"),
        (3, "refused"),
    ]


def test_add_licenses_persist_survives_kill_during_later_batch(monkeypatch):
    # Батч 1 резолвится и ПЕРСИСТИТСЯ; батч 2 "убивает" процесс (SystemExit —
    # BaseException, не Exception — не глотается _request_batch_with_backoff).
    # persist для батча 1 должен УЖЕ случиться к моменту падения — прямое
    # доказательство инкрементальности, не просто верного порядка в списке.
    monkeypatch.setattr(licenses.time, "sleep", lambda *_a: None)

    class _KillOnSecondCall:
        def __init__(self) -> None:
            self.calls = 0

        def request_free_license(self, app_ids):
            self.calls += 1
            if self.calls == 1:
                return (EResult.OK, [1, 2], [])
            raise SystemExit("имитация жёсткого килла процесса")

    persisted: list[tuple[int, str]] = []
    with pytest.raises(SystemExit):
        licenses.add_licenses(
            _KillOnSecondCall(),
            [1, 2, 3, 4],
            batch_size=2,
            persist=lambda appid, outcome: persisted.append((appid, outcome)),
        )

    assert persisted == [(1, "added"), (2, "added")]  # батч 1 пережил килл


def test_add_licenses_without_persist_still_works(monkeypatch):
    # persist опционален (default None) — обратная совместимость с caller'ами,
    # не передающими его.
    monkeypatch.setattr(licenses.time, "sleep", lambda *_a: None)
    client = _FakeClient([(EResult.OK, [1], [])])
    result = licenses.add_licenses(client, [1], batch_size=50)
    assert result.added == [1]


def test_add_licenses_limit_exceeded_stops_immediately(monkeypatch):
    monkeypatch.setattr(licenses.time, "sleep", lambda *_a: None)
    client = _FakeClient(
        [
            (EResult.OK, [1, 2], []),
            (EResult.LimitExceeded, None, None),
            (EResult.OK, [5, 6], []),  # НЕ должен быть вызван
        ]
    )
    result = licenses.add_licenses(client, [1, 2, 3, 4, 5, 6], batch_size=2)
    assert result.added == [1, 2]
    assert result.hit_cap is True
    assert client.calls == [[1, 2], [3, 4]]  # третий батч не запрошен


def test_add_licenses_rate_limit_retries_then_succeeds(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(licenses.time, "sleep", lambda s: sleeps.append(s))
    client = _FakeClient(
        [(EResult.RateLimitExceeded, None, None), (EResult.OK, [1, 2], [])]
    )
    result = licenses.add_licenses(client, [1, 2], batch_size=50)
    assert result.added == [1, 2]
    assert result.hit_cap is False
    assert sleeps == [licenses._TRANSIENT_RETRY_DELAY]
    assert len(client.calls) == 2  # ретрай на ТОМ ЖЕ батче


# Живьём 01.12.2026: после «слишком часто» повтор каждые 30с без предела шёл,
# пока прогон не остановили вручную (по лицензии раз в ~3 минуты).


def test_second_rate_limit_in_a_row_stops_the_run(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(licenses.time, "sleep", lambda s: sleeps.append(s))
    client = _FakeClient([(EResult.RateLimitExceeded, None, None)] * 50)
    persisted: list[tuple[int, str]] = []
    result = licenses.add_licenses(
        client,
        [1, 2, 3, 4],
        batch_size=2,
        persist=lambda a, o: persisted.append((a, o)),
    )
    assert result.rate_limited is True
    assert client.calls == [[1, 2], [1, 2]]  # один повтор, дальше не просим
    assert sleeps == [licenses._TRANSIENT_RETRY_DELAY]
    assert persisted == []  # ни отказа, ни ошибки: попросим в другой раз


def test_an_answer_between_rate_limits_resets_the_counter(monkeypatch):
    monkeypatch.setattr(licenses.time, "sleep", lambda *_a: None)
    limited = (EResult.RateLimitExceeded, None, None)
    client = _FakeClient(
        [limited, (EResult.OK, [1], []), limited, (EResult.OK, [3], [])]
    )
    result = licenses.add_licenses(client, [1, 2, 3, 4], batch_size=2)
    assert result.rate_limited is False
    assert result.added == [1, 3]


def test_silence_between_rate_limits_does_not_reset_the_counter(monkeypatch):
    # Иначе чередование «слишком часто» и Timeout крутилось бы без конца.
    monkeypatch.setattr(licenses.time, "sleep", lambda *_a: None)
    limited = (EResult.RateLimitExceeded, None, None)
    timeout = (EResult.Timeout, None, None)
    client = _FakeClient([limited, timeout, limited, (EResult.OK, [1], [])])
    result = licenses.add_licenses(client, [1, 2], batch_size=2)
    assert result.rate_limited is True
    assert len(client.calls) == 3


def test_grant_before_the_rate_limit_stop_is_kept(_no_time_sleep):
    limited = (EResult.RateLimitExceeded, None, None)
    client = _LiveClient([limited, limited], late=[[1]])
    persisted: list[tuple[int, str]] = []
    result = licenses.add_licenses(
        client,
        [1, 2],
        batch_size=2,
        persist=lambda a, o: persisted.append((a, o)),
    )
    assert result.rate_limited is True
    assert result.added == [1]
    assert persisted == [(1, "added")]


def test_add_licenses_exception_goes_to_error():
    class _BoomClient:
        def request_free_license(self, app_ids):
            raise ConnectionResetError("нет связи")

    result = licenses.add_licenses(_BoomClient(), [1, 2], batch_size=50)
    assert result.error == [1, 2]
    assert result.added == []


def test_add_licenses_timeout_none_granted_retries_then_succeeds(monkeypatch):
    # granted_appids=None (напр. EResult.Timeout — CM не ответил за 10с) —
    # ЗНАЧЕНИЕ ВОЗВРАТА, не исключение. Живая находка: appid с Timeout потом
    # реально появлялись owned — сервер их всё равно обрабатывал, просто не
    # уложился в ответ. Не окончательный отказ — ретраим как RateLimitExceeded,
    # не сразу в error.
    sleeps: list[float] = []
    monkeypatch.setattr(licenses.time, "sleep", lambda s: sleeps.append(s))
    client = _FakeClient(
        [(EResult.Timeout, None, None), (EResult.OK, [1, 2], [])]
    )
    result = licenses.add_licenses(client, [1, 2], batch_size=50)
    assert result.added == [1, 2]
    assert result.error == []
    assert result.refused == []
    assert sleeps == [licenses._TRANSIENT_RETRY_DELAY]
    assert len(client.calls) == 2  # ретрай на ТОМ ЖЕ батче


def test_add_licenses_dead_session_aborts_instead_of_retrying_forever(
    monkeypatch,
):
    # Слепая зона аудита 2026-08-10, расследована и подтверждена: CM-сессия
    # может умереть посреди прогона (сон ноутбука, роуминг WiFi, вход с
    # другого устройства). client.send() на мёртвом соединении ТИХО
    # отбрасывает сообщение (steam/client/__init__.py) — request_free_license
    # после этого ВСЕГДА timeout'ится (granted=None), неотличимо по EResult
    # от молчания на ЖИВОЙ сессии. Без проверки client.connected прогон
    # тратил бы повторы впустую и называл обрыв «Steam не отвечает».
    sleeps: list[float] = []
    monkeypatch.setattr(licenses.time, "sleep", lambda s: sleeps.append(s))
    client = _FakeClient([(EResult.Timeout, None, None)] * 5)
    client.connected = False
    result = licenses.add_licenses(client, [1, 2], batch_size=50)
    assert result.added == []
    assert result.error == []  # не "транзиент одного батча" — сессия целиком
    assert result.session_dead is True
    assert len(client.calls) == 1  # НЕ ретраил на мёртвой сессии
    assert sleeps == []  # не спал 30с без толку


def test_add_licenses_dead_session_stops_remaining_batches(monkeypatch):
    monkeypatch.setattr(licenses.time, "sleep", lambda *_a: None)
    client = _FakeClient(
        [
            (EResult.OK, [1, 2], []),
            (EResult.Timeout, None, None),
            (EResult.OK, [5, 6], []),  # НЕ должен быть вызван
        ]
    )
    client.connected = False
    result = licenses.add_licenses(client, [1, 2, 3, 4, 5, 6], batch_size=2)
    assert result.added == [1, 2]  # первый батч успел до обрыва
    assert result.session_dead is True
    assert client.calls == [[1, 2], [3, 4]]  # третий батч не запрошен


def test_add_licenses_empty_input_no_calls():
    client = _FakeClient([])
    result = licenses.add_licenses(client, [], batch_size=50)
    assert result == licenses.AddResult()
    assert client.calls == []


# ── зависание выдачи DLC (живьём 21.10.2026, аудит B-21 #5) ─────────────────
# 47 Timeout подряд на первой пачке, выдано 0: поздний ответ сервера
# приходил на снятый jobid и терялся, time.sleep замораживал gevent-клиент,
# Timeout ретраился без предела.


class _Msg:
    def __init__(self, granted):
        self.body = type("B", (), {"granted_appids": list(granted)})()


class _LiveClient(_FakeClient):
    """Двойник с событиями: поздний ответ CM приходит во время client.sleep."""

    def __init__(self, responses, late=None):
        super().__init__(responses)
        self._late = list(late or [])  # granted, приходящие на каждый sleep
        self._listeners: dict = {}
        self.sleeps: list[float] = []

    def on(self, event, cb):
        self._listeners.setdefault(event, []).append(cb)

    def remove_listener(self, event, cb):
        self._listeners[event].remove(cb)

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        if self._late:
            granted = self._late.pop(0)
            for cb in list(self._listeners.get(_RESPONSE_EMSG, [])):
                cb(_Msg(granted))


from steam.enums.emsg import EMsg  # noqa: E402

_RESPONSE_EMSG = EMsg.ClientRequestFreeLicenseResponse


@pytest.fixture
def _no_time_sleep(monkeypatch):
    monkeypatch.setattr(
        licenses.time,
        "sleep",
        lambda s: pytest.fail("time.sleep замораживает gevent-клиент"),
    )


def test_late_response_after_timeout_counts_as_added(_no_time_sleep):
    client = _LiveClient([(EResult.Timeout, None, None)], late=[[1, 2]])
    result = licenses.add_licenses(client, [1, 2], batch_size=20)
    assert result.added == [1, 2]
    assert len(client.calls) == 1  # ответ дошёл — повтор не нужен
    assert client.sleeps  # ждали через client.sleep, не time.sleep


def test_late_grant_is_not_refused_on_retry(_no_time_sleep):
    # Выданное в фоне на повторе приходит без этого appid — это не отказ.
    client = _LiveClient(
        [(EResult.Timeout, None, None), (EResult.OK, [2], [])], late=[[1]]
    )
    result = licenses.add_licenses(client, [1, 2, 3], batch_size=20)
    assert result.added == [1, 2]
    assert result.deferred == [3]
    assert result.refused == []
    assert client.calls == [[1, 2, 3], [2, 3]]


def test_batch_is_split_after_two_timeouts(_no_time_sleep):
    client = _LiveClient(
        [
            (EResult.Timeout, None, None),
            (EResult.Timeout, None, None),
            (EResult.OK, [1, 2], []),
            (EResult.OK, [3], []),
        ]
    )
    result = licenses.add_licenses(client, [1, 2, 3, 4], batch_size=20)
    assert result.added == [1, 2, 3]
    assert result.deferred == [4]
    assert result.refused == []
    assert client.calls == [[1, 2, 3, 4], [1, 2, 3, 4], [1, 2], [3, 4]]


def test_single_appid_goes_to_error_after_three_timeouts(_no_time_sleep):
    client = _LiveClient([(EResult.Timeout, None, None)] * 3)
    result = licenses.add_licenses(client, [7], batch_size=20)
    assert result.error == [7]
    assert result.added == [] and result.refused == []
    assert len(client.calls) == 3


def test_steam_silence_stops_the_run(_no_time_sleep):
    # Ни одного ответа за 10 запросов подряд — честный стоп, а не часы
    # повторов по пачкам (20 DLC × 3 попытки на каждое).
    client = _LiveClient([(EResult.Timeout, None, None)] * 100)
    persisted: list[tuple[int, str]] = []
    result = licenses.add_licenses(
        client,
        list(range(1, 41)),
        batch_size=20,
        persist=lambda a, o: persisted.append((a, o)),
    )
    assert result.stalled is True
    assert len(client.calls) == licenses._STALL_ABORT_TIMEOUTS
    assert result.added == [] and result.refused == []


def test_busy_with_empty_grant_is_retried_not_refused(_no_time_sleep):
    client = _LiveClient([(EResult.Busy, [], []), (EResult.OK, [1, 2], [])])
    result = licenses.add_licenses(client, [1, 2], batch_size=20)
    assert result.added == [1, 2]
    assert result.refused == []


def test_listener_is_removed_after_run(_no_time_sleep):
    client = _LiveClient([(EResult.OK, [1], [])])
    licenses.add_licenses(client, [1], batch_size=20)
    assert client._listeners[_RESPONSE_EMSG] == []


# ── выдача без ответа (живьём 30.11.2026, B-29) ─────────────────────────────
# 10 запросов подряд Timeout, а лицензий на аккаунте +7: прогон обрывался как
# «Steam не отвечает», хотя выдача шла.


class _SilentGranter(_LiveClient):
    """Не отвечает, но первые `grants` запросов добавляют по лицензии."""

    def __init__(self, grants: int, then: list[tuple] | None = None):
        super().__init__([])
        self._grants = grants
        self._then = list(then or [])
        self.licenses: dict = {0: object()}

    def request_free_license(self, app_ids):
        self.calls.append(list(app_ids))
        if self._grants:
            self._grants -= 1
            self.licenses[len(self.licenses)] = object()
        elif self._then:
            return self._then.pop(0)
        return (EResult.Timeout, None, None)


def test_silence_with_growing_licenses_does_not_stop_or_split(_no_time_sleep):
    ids = list(range(1, 21))
    client = _SilentGranter(12, then=[(EResult.OK, ids, [])])
    result = licenses.add_licenses(client, ids, batch_size=20)
    assert result.stalled is False
    assert result.added == ids
    assert client.calls == [ids] * 13


def test_batch_is_left_after_as_many_silent_grants_as_it_holds(
    _no_time_sleep,
):
    # Какие именно выданы, без ответа не узнать: пачка откладывается, и
    # прогон идёт дальше, а не просит уже полученное.
    client = _SilentGranter(2, then=[(EResult.OK, [3, 4], [])])
    result = licenses.add_licenses(client, [1, 2, 3, 4], batch_size=2)
    assert client.calls == [[1, 2], [1, 2], [3, 4]]
    assert result.deferred == [1, 2]
    assert result.added == [3, 4]


def test_single_appid_is_not_an_error_while_licenses_grow(_no_time_sleep):
    client = _SilentGranter(1)
    result = licenses.add_licenses(client, [7], batch_size=20)
    assert result.error == []
    assert result.deferred == [7]


def test_silence_stops_the_run_once_licenses_stop_growing(_no_time_sleep):
    client = _SilentGranter(5)
    result = licenses.add_licenses(client, list(range(1, 41)), batch_size=20)
    assert result.stalled is True
    assert len(client.calls) == 5 + licenses._STALL_ABORT_TIMEOUTS
    assert result.error == []


def test_run_logs_how_many_licenses_were_gained(_no_time_sleep, caplog):
    client = _SilentGranter(2)
    with caplog.at_level("INFO", logger="sam_automation"):
        licenses.add_licenses(client, [1, 2], batch_size=20)
    assert "лицензий на аккаунте было 1, стало 3 (+2)" in caplog.text


def test_reconcile_checks_specific_ids_before_retry(
    monkeypatch, _no_time_sleep
):
    client = _SilentGranter(1, then=[(EResult.OK, [22], [])])
    events = []

    def expand(path, packages):
        assert packages == {1}
        return [11, 33], True

    monkeypatch.setattr(
        "app.steam.packageinfo.expand_packages_with_status", expand
    )
    result = licenses.add_licenses(
        client,
        [11, 22, 33],
        batch_size=2,
        steam_path="steam",
        journal=lambda event, **fields: events.append((event, fields)),
    )
    assert client.calls == [[11, 22], [22]]
    assert result.added == [11, 22, 33]
    assert not result.error and not result.refused
    assert [
        fields["confirmed"] for event, fields in events if event == "reconcile"
    ] == [[11]]


@pytest.mark.parametrize(
    ("apps", "complete", "added", "deferred"),
    [([11], False, [11], [22]), ([99], True, [], [11, 22])],
)
def test_unresolved_growth_is_deferred_not_refused(
    monkeypatch, _no_time_sleep, apps, complete, added, deferred
):
    client = _SilentGranter(1)
    monkeypatch.setattr(
        "app.steam.packageinfo.expand_packages_with_status",
        lambda *_: (apps, complete),
    )
    result = licenses.add_licenses(client, [11, 22], steam_path="steam")
    assert client.calls == [[11, 22]]
    assert result.added == added and result.deferred == deferred
    assert not result.error and not result.refused


def test_confirmed_saved_before_retry_is_interrupted(
    monkeypatch, _no_time_sleep
):
    client = _SilentGranter(1)
    saved = []
    original = client.request_free_license

    def request(ids):
        if client.calls:
            assert ids == [22]
            raise KeyboardInterrupt
        return original(ids)

    client.request_free_license = request
    monkeypatch.setattr(
        "app.steam.packageinfo.expand_packages_with_status",
        lambda *_: ([11], True),
    )
    with pytest.raises(KeyboardInterrupt):
        licenses.add_licenses(
            client,
            [11, 22],
            steam_path="steam",
            persist=lambda gid, outcome: saved.append((gid, outcome)),
        )
    assert saved == [(11, "added")]
