"""Сверка истории с разными по полноте источниками Steam."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import scripts.verify.verify_state as gt
from app.config import Config

SID = "76561197960287930"


@pytest.fixture
def sources(monkeypatch, tmp_path):
    for state, name in [
        (gt.free_games_state, "free"),
        (gt.demos_state, "demos"),
    ]:
        path = tmp_path / name
        path.write_text("10" if name == "free" else "20")
        monkeypatch.setattr(state, "ADDED_FILE", path)
    monkeypatch.setattr(gt.wishlist_state, "load_added_ids", lambda: {30})
    api = Mock(return_value=[{"appid": 10}, {"appid": 20}])
    wish = Mock(return_value={30})
    cm = Mock(return_value={20})
    monkeypatch.setattr(gt, "fetch_owned_games", api)
    monkeypatch.setattr(gt, "fetch_wishlist_ids", wish)
    monkeypatch.setattr(gt, "_license_ids", cm)
    return api, wish, cm


def check(licenses=False):
    return gt.verify("key", SID, "steam", licenses=licenses)


def test_one_web_call_covers_both_lists(sources):
    api, wish, cm = sources
    assert check() == 0
    api.assert_called_once_with("key", SID)
    wish.assert_called_once_with(SID)
    cm.assert_not_called()


def test_wishlist_only_accepts_owned_games(sources, monkeypatch):
    api, wish, cm = sources
    gt.free_games_state.ADDED_FILE.unlink()
    gt.demos_state.ADDED_FILE.unlink()
    monkeypatch.setattr(gt.wishlist_state, "load_added_ids", lambda: {10, 30})
    wish.return_value = set()
    cm.return_value = {30}
    assert check() == 1
    assert check(True) == 0
    cm.assert_called_once_with(SID, "steam")


def test_wishlist_warns_only_about_unresolved_entries(
    sources, monkeypatch, caplog
):
    monkeypatch.setattr(
        gt.wishlist_state, "load_added_ids", lambda: {10, 30, 40}
    )
    with caplog.at_level("INFO", logger=gt.log.name):
        assert check() == 1
    assert (
        "в списке 1, вне списка с лицензией 1, без подтверждения 1"
        in caplog.text
    )
    assert "AppID): [40]" in caplog.text


def test_web_omission_is_not_a_lost_license(sources):
    api, _, cm = sources
    api.return_value = [{"appid": 10}]
    assert check() == 2
    assert check(True) == 0
    cm.assert_called_once_with(SID, "steam")


def test_missing_from_both_is_unconfirmed(sources):
    api, _, cm = sources
    api.return_value = []
    cm.return_value = {10}
    assert check(True) == 2


def test_empty_history_needs_no_network(sources, monkeypatch):
    gt.free_games_state.ADDED_FILE.unlink()
    gt.demos_state.ADDED_FILE.unlink()
    monkeypatch.setattr(gt.wishlist_state, "load_added_ids", set)
    assert check(True) == 0
    for call in sources:
        call.assert_not_called()


def test_bad_local_history_is_incomplete(sources):
    gt.demos_state.ADDED_FILE.write_text("bad")
    assert check() == 2
    sources[1].assert_called_once()


def test_failed_api_checks_do_not_hide_other_results(sources):
    api, wish, _ = sources
    api.side_effect = RuntimeError("unavailable")
    assert check() == 2
    wish.return_value = set()
    assert check() == 1
    wish.side_effect = RuntimeError("unavailable")
    assert check() == 2


@pytest.mark.parametrize("error", [RuntimeError("expired"), SystemExit("busy")])
def test_failed_optional_login_is_reported(sources, error):
    sources[2].side_effect = error
    assert check(True) == 2


def test_main_reports_wishlist_difference(sources, monkeypatch):
    sources[1].return_value = set()
    monkeypatch.setattr(gt, "setup_logging", lambda **kw: None)
    monkeypatch.setattr(
        gt, "load_config", lambda: Config(steam_api_key="key", steam_id=SID)
    )
    monkeypatch.setattr(gt, "validate", lambda cfg: None)
    monkeypatch.setattr(gt, "resolve_steam_id", lambda key, sid: sid)
    with pytest.raises(SystemExit) as exc:
        gt.main()
    assert exc.value.code == 1


def test_package_lookup_requires_matching_account(monkeypatch, tmp_path):
    cache = tmp_path / "appcache"
    cache.mkdir()
    (cache / "packageinfo.vdf").touch()
    client = SimpleNamespace(steam_id=1, licenses={7: None})
    session = Mock(side_effect=lambda **kw: nullcontext(client))
    expand = Mock(return_value=[20])
    monkeypatch.setattr(gt, "cm_session", session)
    monkeypatch.setattr(gt, "library_lock", lambda *_: nullcontext())
    monkeypatch.setattr(gt, "expand_packages_to_apps", expand)
    with pytest.raises(RuntimeError):
        gt._license_ids(SID, str(tmp_path))
    expand.assert_not_called()
    client.steam_id = int(SID)
    assert gt._license_ids(SID, str(tmp_path)) == {20}
    session.assert_called_with(token_only=True)
    expand.assert_called_once_with(str(tmp_path), {7})
