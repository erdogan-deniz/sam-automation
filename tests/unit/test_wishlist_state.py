"""Тесты resume-состояния app/wishlist/state.py (candidates/added/refused/error)."""

from __future__ import annotations

from pathlib import Path

import pytest

import app.wishlist.state as state_mod


def _patch_all(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        state_mod, "CANDIDATES_FILE", tmp_path / "candidates.txt"
    )
    monkeypatch.setattr(state_mod, "ADDED_FILE", tmp_path / "added.txt")
    monkeypatch.setattr(state_mod, "REFUSED_FILE", tmp_path / "refused.txt")
    monkeypatch.setattr(state_mod, "ERROR_FILE", tmp_path / "error.txt")


def test_load_candidates_empty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_all(monkeypatch, tmp_path)
    assert state_mod.load_candidates() == []


def test_save_and_load_candidates_sorted_deduped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_all(monkeypatch, tmp_path)
    state_mod.save_candidates([730, 10, 730, 440])
    assert state_mod.load_candidates() == [10, 440, 730]


def test_mark_added_and_load(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_all(monkeypatch, tmp_path)
    state_mod.mark_added(730)
    state_mod.mark_added(10)
    assert state_mod.load_added_ids() == {730, 10}


def test_mark_refused_and_load(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_all(monkeypatch, tmp_path)
    state_mod.mark_refused(440)
    assert state_mod.load_refused_ids() == {440}


def test_mark_error_and_load(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_all(monkeypatch, tmp_path)
    state_mod.mark_error(20)
    assert state_mod.load_error_ids() == {20}


def test_clear_error_ids_removes_only_error_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_all(monkeypatch, tmp_path)
    state_mod.mark_added(730)
    state_mod.mark_error(20)
    state_mod.clear_error_ids()
    assert state_mod.load_error_ids() == set()
    assert state_mod.load_added_ids() == {730}  # added не тронут


def test_unmark_added_removes_only_that_appid(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # B-18: удалённая из вишлиста не вышедшая игра должна вернуться в
    # кандидатов, когда выйдет, — а added вычитается из кандидатов.
    _patch_all(monkeypatch, tmp_path)
    state_mod.mark_added(10)
    state_mod.mark_added(20)
    state_mod.unmark_added(10)
    state_mod.unmark_added(99)  # отсутствующий — не ошибка
    assert state_mod.load_added_ids() == {20}


def test_clear_state_removes_everything(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_all(monkeypatch, tmp_path)
    state_mod.save_candidates([730])
    state_mod.save_candidates([731], {"hardware"})
    state_mod.mark_added(730)
    state_mod.mark_refused(10)
    state_mod.mark_error(20)
    state_mod.clear_state()
    assert state_mod.load_candidates() == []
    assert state_mod.load_candidates({"hardware"}) == []
    assert state_mod.load_added_ids() == set()
    assert state_mod.load_refused_ids() == set()
    assert state_mod.load_error_ids() == set()


def test_candidates_kept_apart_per_type_set(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # B-14: --list одного набора типов не показывает кандидатов другого.
    _patch_all(monkeypatch, tmp_path)
    state_mod.save_candidates([10, 20])
    state_mod.save_candidates([30], {"hardware"})
    state_mod.save_candidates([40], {"software", "games"})
    assert state_mod.load_candidates() == [10, 20]
    assert state_mod.load_candidates({"hardware"}) == [30]
    assert state_mod.load_candidates({"games", "software"}) == [40]


def test_candidates_file_names(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_all(monkeypatch, tmp_path)
    assert state_mod.candidates_file().name == "candidates.txt"
    assert (
        state_mod.candidates_file({"hardware"}).name
        == "candidates_hardware.txt"
    )
    # Порядок имени канонический, не порядок флагов.
    assert (
        state_mod.candidates_file({"software", "games"}).name
        == "candidates_games_software.txt"
    )
    # Все флаги разом — то же, что без флагов.
    assert state_mod.candidates_file(state_mod.ALL_TYPES).name == (
        "candidates.txt"
    )


def test_batch_recovers_order_and_compacts(monkeypatch, tmp_path):
    _patch_all(monkeypatch, tmp_path)
    state_mod.mark_added(10)
    with state_mod.batch_changes():
        state_mod.unmark_added(10)
        state_mod.mark_added(12)
        state_mod.unmark_added(12)
        state_mod.mark_added(10)
        assert state_mod.ADDED_FILE.read_text() == "10\n"
        assert state_mod._journal().exists()
        # Читатель видит результат, но не меняет файлы.
        assert state_mod.load_added_ids() == {10}
        state_mod.mark_added(7)
    assert state_mod.ADDED_FILE.read_text() == "7\n10\n"
    assert not state_mod._journal().exists()


def test_interrupted_merge_replays_once(monkeypatch, tmp_path):
    _patch_all(monkeypatch, tmp_path)
    state_mod.mark_added(1)
    with monkeypatch.context() as m:
        original = state_mod._atomic_write_text

        def fail(path, text, **kwargs):
            original(path, text, **kwargs)
            if path == state_mod.ADDED_FILE:
                raise OSError("interrupted")

        m.setattr(state_mod, "_atomic_write_text", fail)
        with pytest.raises(OSError):
            state_mod.mark_added(2)
    assert state_mod._journal().exists()
    assert state_mod.load_added_ids() == {1, 2}
    with state_mod.batch_changes():
        pass
    assert not state_mod._journal().exists()


def test_reset_cannot_resurrect_pending(monkeypatch, tmp_path):
    _patch_all(monkeypatch, tmp_path)
    with state_mod.batch_changes():
        state_mod.mark_added(42)
        state_mod.clear_state()
    assert state_mod.load_added_ids() == set()


def test_abrupt_exit_is_recovered_by_next_reader(monkeypatch, tmp_path):
    import subprocess
    import sys

    _patch_all(monkeypatch, tmp_path)
    code = """
import os,sys
from pathlib import Path
from app.wishlist import state
state.ADDED_FILE=Path(sys.argv[1])
state.ERROR_FILE=state.ADDED_FILE.with_name("error.txt")
with state.batch_changes():
    state.mark_added(17)
    os._exit(37)
"""
    result = subprocess.run(
        [sys.executable, "-c", code, str(state_mod.ADDED_FILE)], timeout=15
    )
    assert result.returncode == 37
    assert state_mod._journal().exists()
    assert state_mod.load_added_ids() == {17}
    assert not state_mod.ADDED_FILE.exists()
    with state_mod.batch_changes():
        pass
    assert not state_mod._journal().exists()


def test_bad_base_file_never_gets_overwritten(monkeypatch, tmp_path):
    _patch_all(monkeypatch, tmp_path)
    state_mod.ADDED_FILE.write_text("bad")
    with pytest.raises(ValueError):
        state_mod.mark_added(42)
    assert state_mod.ADDED_FILE.read_text() == "bad"
    state_mod.ADDED_FILE.write_text("1")
    assert state_mod.load_added_ids() == {1, 42}
