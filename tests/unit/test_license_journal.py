"""Тесты журнала запросов бесплатных лицензий (замер лимита Steam, B-29)."""

from __future__ import annotations

import json
import os

os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")

import pytest  # noqa: E402
from steam.enums import EResult  # noqa: E402
from steam.enums.emsg import EMsg  # noqa: E402

from app.free_games import journal, licenses  # noqa: E402


class _Client:
    """Двойник CM-клиента: ответы по очереди, счётчик лицензий растёт."""

    def __init__(self, responses: list[tuple]) -> None:
        self._responses = list(responses)
        self.licenses: dict = {100: object()}
        self._listeners: dict = {}

    def on(self, event, cb):
        self._listeners.setdefault(event, []).append(cb)

    def remove_listener(self, event, cb):
        self._listeners[event].remove(cb)

    def sleep(self, _seconds):
        pass

    def request_free_license(self, app_ids):
        eresult, granted, packages = self._responses.pop(0)
        if granted is not None:
            for appid in granted:
                self.licenses[appid] = object()
            body = type(
                "B", (), {"eresult": int(eresult), "granted_appids": granted}
            )()
            msg = type("M", (), {"body": body})()
            for cb in list(
                self._listeners.get(EMsg.ClientRequestFreeLicenseResponse, [])
            ):
                cb(msg)
        return eresult, granted, packages


def _recorder():
    events: list[tuple[str, dict]] = []
    return events, lambda event, **fields: events.append((event, fields))


def test_each_request_is_recorded_with_result_and_license_count():
    events, record = _recorder()
    client = _Client(
        [(EResult.RateLimitExceeded, None, None), (EResult.OK, [1], [])]
    )
    licenses.add_licenses(client, [1, 2, 3], journal=record)

    requests = [f for e, f in events if e == "request"]
    assert [r["result"] for r in requests] == ["RateLimitExceeded", "OK"]
    assert requests[0]["asked"] == [1, 2, 3]
    assert requests[0]["granted"] is None
    assert requests[0]["licenses"] == 1
    assert requests[1]["granted"] == [1]
    assert requests[1]["licenses"] == 2  # выдача видна по счётчику
    assert requests[1]["sec"] >= 0


def test_every_server_response_is_recorded():
    # Сюда же попадают поздние ответы, которые библиотека выбрасывает.
    events, record = _recorder()
    licenses.add_licenses(_Client([(EResult.OK, [1], [])]), [1], journal=record)
    responses = [f for e, f in events if e == "response"]
    assert responses == [{"result": "OK", "granted": [1], "licenses": 2}]


def test_run_start_and_end_are_recorded():
    events, record = _recorder()
    licenses.add_licenses(
        _Client([(EResult.OK, [2], [])]), [1, 2, 3], journal=record
    )
    assert events[0] == ("start", {"pending": 3, "licenses": 1})
    assert events[-1] == (
        "end",
        {
            "stop": "done",
            "added": 1,
            "refused": 1,
            "deferred": 1,
            "error": 0,
            "licenses": 2,
        },
    )


def test_end_names_the_reason_of_the_stop():
    events, record = _recorder()
    client = _Client([(EResult.LimitExceeded, None, None)])
    licenses.add_licenses(client, [1], journal=record)
    assert events[-1][1]["stop"] == "hit_cap"


def test_end_is_recorded_when_the_run_is_interrupted():
    events, record = _recorder()

    class _Interrupted(_Client):
        def request_free_license(self, app_ids):
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        licenses.add_licenses(_Interrupted([]), [1], journal=record)
    assert events[-1][0] == "end"
    assert events[-1][1]["stop"] == "interrupted"


def test_journal_appends_one_json_line_per_event(monkeypatch, tmp_path):
    path = tmp_path / "sub" / "journal.jsonl"
    monkeypatch.setattr(journal, "JOURNAL_FILE", path)
    write = journal.Journal("demos")
    write("start", pending=2, licenses=5)
    write("request", asked=[1], result="OK")

    rows = [json.loads(s) for s in path.read_text("utf-8").splitlines()]
    assert [r["event"] for r in rows] == ["start", "request"]
    assert {r["source"] for r in rows} == {"demos"}
    assert rows[0]["run"] == rows[1]["run"]
    assert rows[0]["pending"] == 2
    assert rows[0]["ts"][10] == "T"


def test_journal_write_failure_does_not_stop_the_run(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "JOURNAL_FILE", tmp_path)  # это папка
    journal.Journal("demos")("start", pending=1)


def test_dead_session_does_not_report_zero_licenses(caplog):
    # Живьём 30.11.2026: при обрыве библиотека очищает client.licenses, и
    # прогон отчитался «было 14292, стало 0 (+-14292)».
    events, record = _recorder()

    class _Drops(_Client):
        def request_free_license(self, app_ids):
            if self._responses:
                return super().request_free_license(app_ids)
            self.licenses = {}
            self.connected = False
            return (EResult.Timeout, None, None)

    client = _Drops([(EResult.OK, [1], [])])
    with caplog.at_level("INFO", logger="sam_automation"):
        licenses.add_licenses(client, [1, 2], batch_size=1, journal=record)

    assert events[-1][1]["stop"] == "session_dead"
    assert events[-1][1]["licenses"] == 2
    assert "было 1, стало 2 (+1)" in caplog.text


def test_logoff_reason_from_steam_is_recorded(caplog):
    events, record = _recorder()

    class _LoggedOff(_Client):
        def request_free_license(self, app_ids):
            body = type(
                "B", (), {"eresult": int(EResult.LogonSessionReplaced)}
            )()
            msg = type("M", (), {"body": body})()
            for cb in list(self._listeners.get(EMsg.ClientLoggedOff, [])):
                cb(msg)
            self.connected = False
            return (EResult.Timeout, None, None)

    client = _LoggedOff([])
    licenses.add_licenses(client, [1], journal=record)

    logoffs = [f for e, f in events if e == "logoff"]
    assert logoffs == [{"result": "LogonSessionReplaced"}]
    assert "LogonSessionReplaced" in caplog.text
    assert client._listeners[EMsg.ClientLoggedOff] == []


def test_end_names_the_rate_limit_stop():
    events, record = _recorder()
    client = _Client([(EResult.RateLimitExceeded, None, None)] * 2)
    licenses.add_licenses(client, [1], journal=record)
    assert events[-1][1]["stop"] == "rate_limited"
