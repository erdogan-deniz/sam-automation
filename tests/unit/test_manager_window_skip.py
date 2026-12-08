"""Тесты process_game: SAM отказался выставить достижение.

Живьём 02.12.2026 (игра 5205880): SAM отменяет всё сохранение из-за одного
достижения («setting the state for ACH_…, aborting store»), список при этом
обновляется. Снимаем галочку с отвергнутого, снова Unlock All и Commit.

Фейки — plain-классы только с теми методами, что есть у UIAWrapper.
"""

from __future__ import annotations

import pytest

import app.sam.manager_window as mw
from app.exceptions import SAMAchievementRejected, SAMGameError
from app.sam.manager_window import process_game

from .test_manager_window import (
    _PID,
    _STORED,
    _App,
    _manager_window,
    _sam_answers,
    _Window,
)

_REJECT_TEXT = (
    "An error occurred while setting the state for {}, aborting store."
)


def _rejected(api_name: str) -> tuple[str, str]:
    return ("Error", _REJECT_TEXT.format(api_name))


class _Toggle:
    """Галочка строки списка (iface_toggle у UIAWrapper)."""

    def __init__(self) -> None:
        self.CurrentToggleState = 1  # после Unlock All все отмечены
        self.toggles = 0

    def Toggle(self) -> None:  # noqa: N802 — имя метода UIA
        self.toggles += 1
        self.CurrentToggleState = 0 if self.CurrentToggleState else 1


class _Text:
    def __init__(self, text: str) -> None:
        self._text = text

    def window_text(self):
        return self._text


class _Row:
    """Строка списка достижений: название, описание, галочка."""

    def __init__(self, name: str, desc: str, achieved: bool = False) -> None:
        self._name = name
        self._desc = desc
        self.achieved = achieved
        self.iface_toggle = _Toggle()
        self.iface_toggle.CurrentToggleState = 1 if achieved else 0

    def refresh(self) -> None:
        """SAM обновил список из Steam: галочка = уже открыто."""
        self.iface_toggle.CurrentToggleState = 1 if self.achieved else 0

    def window_text(self):
        return self._name

    def friendly_class_name(self):
        return "ListItem"

    def children(self):
        return [_Text(self._name), _Text(self._desc), _Text("")]


class _Node:
    """Контейнер с automation_id (Tab / Pane / List): только children()."""

    def __init__(self, aid: str, *kids) -> None:
        self._aid = aid
        self._kids = list(kids)

    def automation_id(self):
        return self._aid

    def children(self):
        return self._kids


def _manager_with_rows(*rows: _Row) -> _Window:
    listview = _Node("_AchievementListView", *rows)
    page = _Node("_AchievementsTabPage", listview)
    tab = _Node("_MainTabControl", page)
    return _manager_window(tab)


class _Run:
    """Прогон process_game: клики по порядку и ответы SAM после каждого."""

    def __init__(self, monkeypatch, rows: list, answers_after_click: dict):
        self.clicks = 0
        self.win = win = _manager_with_rows(*rows)
        queues = {n: list(d) for n, d in answers_after_click.items()}

        def click(coords):
            self.clicks += 1
            if (
                self.clicks % 2 == 1
            ):  # нечётные клики — Unlock All: все отмечены
                for row in rows:
                    row.iface_toggle.CurrentToggleState = 1

        def take(pid):
            queue = queues.get(self.clicks, [])
            if not queue:
                return None
            dialog = queue.pop(0)
            for row in rows:
                if "Stored" in dialog[1]:  # Commit дошёл: отмеченное сохранено
                    row.achieved = row.achieved or bool(
                        row.iface_toggle.CurrentToggleState
                    )
                row.refresh()  # после окна итога SAM обновляет список
            return dialog

        cache = mw._ButtonCache()
        cache.unlock_all_dx = cache.unlock_all_dy = 10
        cache.commit_dx = cache.commit_dy = 20
        cache._calibrated = True
        monkeypatch.setattr(mw, "_cache", cache)
        monkeypatch.setattr(mw, "_find_manager_window", lambda _a: win)
        monkeypatch.setattr(mw, "_check_game_status", lambda *a, **k: (None, 3))
        monkeypatch.setattr(mw.time, "sleep", lambda _s: None)
        monkeypatch.setattr(mw.mouse, "click", click)
        monkeypatch.setattr(mw, "_take_dialog", take)
        monkeypatch.setattr(mw, "_foreground_pid", lambda: _PID)
        monkeypatch.setattr(mw, "_DIALOG_SETTLE", 0.0)
        monkeypatch.setattr(mw, "_COMMIT_CONFIRM_TIMEOUT", 0.2)

    def labels(self, monkeypatch, table: dict) -> None:
        monkeypatch.setattr(
            mw,
            "_labels_for",
            lambda game_id, api_name, steam_path: table.get(
                api_name, (set(), set())
            ),
        )

    def go(self):
        return process_game(_App(self.win), 123, load_timeout=1)


def test_rejected_achievement_is_a_game_error():
    exc = SAMAchievementRejected(5, "ACH_X", "SAM не сохранил: текст")
    assert isinstance(exc, SAMGameError)
    assert exc.achievement_id == "ACH_X"
    assert exc.message == "SAM не сохранил: текст"


def test_await_stored_names_the_rejected_achievement(monkeypatch):
    _sam_answers(monkeypatch, _rejected("ACH_H08_LEGION"))
    with pytest.raises(SAMAchievementRejected, match="не сохранил") as info:
        mw._await_stored(_PID, 5)
    assert info.value.achievement_id == "ACH_H08_LEGION"


def test_rejected_achievement_is_unchecked_and_rest_stored(monkeypatch):
    rows = [_Row("One", "d1"), _Row("Two", "d2"), _Row("Three", "d3")]
    run = _Run(
        monkeypatch,
        rows,
        {2: [_rejected("ACH_TWO")], 4: [_STORED]},
    )
    run.labels(monkeypatch, {"ACH_TWO": ({"Two", "Два"}, {"d2"})})

    result = run.go()

    assert [r.iface_toggle.toggles for r in rows] == [0, 1, 0]
    assert run.clicks == 4  # Unlock All, Commit, Unlock All, Commit
    assert result.newly_unlocked == 7
    assert result.rejected == ["ACH_TWO"]


def test_each_new_rejection_joins_the_skip_list(monkeypatch):
    rows = [_Row("One", "d1"), _Row("Two", "d2"), _Row("Three", "d3")]
    run = _Run(
        monkeypatch,
        rows,
        {2: [_rejected("ACH_ONE")], 4: [_rejected("ACH_TWO")], 6: [_STORED]},
    )
    run.labels(
        monkeypatch,
        {"ACH_ONE": ({"One"}, {"d1"}), "ACH_TWO": ({"Two"}, {"d2"})},
    )

    result = run.go()

    # SAM обновляет список после отказа: на втором круге строка One снимается
    # заново, на третьем — обе
    assert [r.iface_toggle.toggles for r in rows] == [2, 1, 0]
    assert result.rejected == ["ACH_ONE", "ACH_TWO"]
    assert run.clicks == 6


def test_description_picks_the_right_row_among_same_names(monkeypatch):
    rows = [_Row("Same", "first"), _Row("Same", "second")]
    run = _Run(
        monkeypatch,
        rows,
        {2: [_rejected("ACH_B")], 4: [_STORED]},
    )
    run.labels(monkeypatch, {"ACH_B": ({"Same"}, {"second"})})

    run.go()

    assert [r.iface_toggle.toggles for r in rows] == [0, 1]


def test_rejection_with_unknown_labels_stays_error(monkeypatch):
    # Названия в схеме не нашли — снимать нечего: честная ошибка, без повторов.
    rows = [_Row("One", "d1")]
    run = _Run(monkeypatch, rows, {2: [_rejected("ACH_X")]})
    run.labels(monkeypatch, {})

    with pytest.raises(SAMAchievementRejected, match="ACH_X.*схеме"):
        run.go()
    assert run.clicks == 2
    assert rows[0].iface_toggle.toggles == 0


def test_rejection_with_label_missing_in_list_stays_error(monkeypatch):
    run = _Run(
        monkeypatch,
        [_Row("One", "d1")],
        {2: [_rejected("ACH_X")]},
    )
    run.labels(monkeypatch, {"ACH_X": ({"Нет такой"}, {"-"})})

    with pytest.raises(SAMAchievementRejected, match="нет подходящей строки"):
        run.go()
    assert run.clicks == 2


def test_same_achievement_rejected_again_stays_error(monkeypatch):
    # Галочку сняли, а SAM снова ругается на то же — вечно крутиться нельзя.
    run = _Run(
        monkeypatch,
        [_Row("One", "d1")],
        {2: [_rejected("ACH_ONE")], 4: [_rejected("ACH_ONE")]},
    )
    run.labels(monkeypatch, {"ACH_ONE": ({"One"}, {"d1"})})

    with pytest.raises(SAMAchievementRejected, match="повторный отказ"):
        run.go()
    assert run.clicks == 4


def test_rejection_limit_stops_the_loop(monkeypatch):
    monkeypatch.setattr(mw, "_MAX_REJECTED", 2)
    rows = [_Row(n, n.lower()) for n in ("A", "B", "C", "D")]
    run = _Run(
        monkeypatch,
        rows,
        {
            2: [_rejected("ACH_A")],
            4: [_rejected("ACH_B")],
            6: [_rejected("ACH_C")],
            8: [_STORED],
        },
    )
    run.labels(
        monkeypatch,
        {f"ACH_{n}": ({n}, {n.lower()}) for n in ("A", "B", "C")},
    )

    with pytest.raises(SAMAchievementRejected, match="предел пропусков"):
        run.go()
    assert run.clicks == 6  # третий отказ уже не повторяется


def test_clean_game_has_no_rejected(monkeypatch):
    run = _Run(monkeypatch, [_Row("One", "d1")], {2: [_STORED]})

    result = run.go()

    assert result.rejected == []
    assert run.clicks == 2


def test_rejected_game_counts_what_the_list_shows(monkeypatch):
    # SAM пишет «Stored N» только про последний круг: накопленные в прошлых
    # кругах достижения улетают на сервер вместе с ним. Честное число —
    # сколько строк списка стало открытыми.
    rows = [
        _Row("Old", "d0", achieved=True),
        _Row("Bad", "d1"),
        _Row("Two", "d2"),
        _Row("Three", "d3"),
    ]
    run = _Run(
        monkeypatch,
        rows,
        {
            2: [_rejected("ACH_BAD")],
            4: [("Information", "Stored 1 achievements and 0 statistics.")],
        },
    )
    run.labels(monkeypatch, {"ACH_BAD": ({"Bad"}, {"d1"})})

    result = run.go()

    assert result.rejected == ["ACH_BAD"]
    assert result.newly_unlocked == 2  # Two и Three, а не «1» из окна SAM


def test_ambiguous_row_stops_before_toggle(monkeypatch):
    rows = [_Row("Same", "desc"), _Row("Same", "desc")]
    run = _Run(monkeypatch, rows, {2: [_rejected("ACH_X")]})
    run.labels(monkeypatch, {"ACH_X": ({"Same"}, {"desc"})})
    with pytest.raises(SAMAchievementRejected, match="неоднозначное"):
        run.go()
    assert all(row.iface_toggle.toggles == 0 for row in rows)


def test_changed_description_blocks_toggle(monkeypatch):
    row = _Row("Same", "other")
    monkeypatch.setattr(mw, "_list_rows", lambda window: [row])
    assert not mw._uncheck_rows(None, {0: ("Same", "original")})
    assert row.iface_toggle.toggles == 0
