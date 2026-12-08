"""Проверяем справку всех точек входа до работы с настройками и Steam."""

import runpy
import sys
from pathlib import Path

import pytest

from app import config, logging_setup, run_lock


@pytest.mark.parametrize(
    "script",
    [
        "scan_library.py",
        "verify/verify_state.py",
        "cards/farm_cards.py",
        "achievements/farm_achievements.py",
        "playtime/boost_playtime.py",
        "library/add_demos.py",
        "library/add_free_content.py",
        "library/clean_wishlist.py",
        "library/fill_wishlist.py",
        "library/sell_inventory.py",
    ],
)
def test_help_before_side_effects(script, monkeypatch, capsys):
    def unexpected(*args, **kwargs):
        pytest.fail("Справка запустила рабочий сценарий")

    monkeypatch.setattr(config, "load_config", unexpected)
    monkeypatch.setattr(logging_setup, "setup_logging", unexpected)
    monkeypatch.setattr(run_lock, "acquire_run_lock", unexpected)
    monkeypatch.setattr(run_lock, "library_lock", unexpected)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    path = Path(__file__).resolve().parents[2] / "scripts" / script
    monkeypatch.setattr(sys, "argv", [str(path), "--help"])
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(path), run_name="__main__")
    assert stopped.value.code == 0
    assert "--help" in capsys.readouterr().out
