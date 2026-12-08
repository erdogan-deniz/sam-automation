import json

import pytest

from app.exceptions import SAMError
from app.inventory import fees, state
from app.inventory import reconcile as rec
from scripts.library import sell_inventory as cli

SID = "76561197960287930"


@pytest.fixture(autouse=True)
def local(tmp_path, monkeypatch):
    for name in ("PENDING", "LISTED", "SOLD", "GROUND", "REFUSED", "UNCERTAIN"):
        monkeypatch.setattr(
            state, name + "_FILE", tmp_path / (name.lower() + ".txt")
        )
    monkeypatch.setattr(rec, "_SIZE", 2)


def lot(a, **kw):
    return {
        "listing": {
            "listingid": str(a + 100),
            "steamid_lister": SID,
            "asset": {"id": str(a), "appid": 753, "contextid": "6"},
            "currencyid": 2005,
            "original_price_per_unit": 161,
            "steam_fee_per_unit": 83,
            "publisher_fee_per_unit": 83,
            "fee_per_unit": 166,
        },
        "event_type": 3,
        "purchase": {"received_amount": 161},
        **kw,
    }


def page(section, rows, number=1, total=None, sid=SID):
    key = (
        ["history", None]
        if section == "history"
        else ["listings", {"category": "active", "bGetAllData": True}]
    )
    data = {
        "eResult": 1,
        "cTotal": len(rows) if total is None else total,
        "rgItems": rows,
    }
    query = {"queryKey": key + [number - 1, 2], "state": {"data": data}}
    root = {
        "UserConfig": {"logged_in": True, "steamid": sid},
        "renderContext": {"queryData": json.dumps({"queries": [query]})},
    }
    return (
        '<script type="application/json" id="valve-ssr-data">'
        + json.dumps(root)
        + "</script>"
    )


def test_preview_sync_and_later_sale():
    for a in (1, 2, 3):
        state.mark_pending(a)

    def read(section, n):
        if section == "activelistings":
            return page(section, [lot(1)])
        return page(
            section,
            [lot(9), lot(8)] if n == 1 else [lot(2), lot(3, event_type=4)],
            n,
            4,
        )

    assert rec.sync(read, SID, apply=False, sleep=lambda _: None) == 2
    assert state.load_pending() == {1, 2, 3}
    for _ in range(2):
        assert rec.sync(read, SID, apply=True, sleep=lambda _: None) == 2
        assert state.load_pending() == {3}
        assert state.load_listed() == {1}
        assert state.SOLD_FILE.read_text().split() == ["2"]
    assert (
        rec.sync(
            lambda s, n: page(
                s, [] if s == "activelistings" else [lot(1), lot(3)]
            ),
            SID,
            apply=True,
        )
        == 0
    )
    assert not state.load_pending() and not state.load_listed()
    state.reset()
    assert state.load_handled() == {1, 2, 3}
    assert not state.reserve(2)


@pytest.mark.parametrize(
    "bad",
    [
        "login",
        page("history", [], sid="1"),
        page("history", [], total=1),
        page("history", [], number=2),
        page("history", [lot(2), lot(2)]),
        page("history", [lot(1)]),
    ],
)
def test_bad_history_never_commits_partial_results(bad):
    state.mark_pending(1)
    state.mark_pending(2)
    with pytest.raises(SAMError):
        rec.sync(
            lambda s, n: page(s, [lot(1)]) if s == "activelistings" else bad,
            SID,
            apply=True,
        )
    assert state.load_pending() == {1, 2} and not state.load_listed()
    assert not state.SOLD_FILE.exists()


def test_concurrent_changes_are_preserved():
    state.mark_pending(1)
    state.mark_pending(2)
    with pytest.raises(ValueError):
        state.reconcile({1}, set(), {1})
    assert state.load_pending() == {1, 2}


def test_interrupted_transfer_can_be_repeated(monkeypatch):
    state.mark_pending(1)
    state.mark_pending(2)
    original = state._atomic_write_text

    def fail(path, *args, **kw):
        if path == state.PENDING_FILE:
            raise OSError("disk")
        original(path, *args, **kw)

    with monkeypatch.context() as m:
        m.setattr(state, "_atomic_write_text", fail)
        with pytest.raises(OSError):
            state.reconcile({1}, {2}, {1, 2})
    assert state.load_handled() == {1, 2}
    state.reconcile({1}, {2}, {1, 2})
    assert not state.load_pending() and state.load_listed() == {1}


def test_fee_changes_with_live_lots():
    row = lot(1)

    def read(s, n):
        return page(s, [row])

    assert rec.current_minimum(read, SID, 5) == 83
    row["listing"].update(
        steam_fee_per_unit=85, publisher_fee_per_unit=85, fee_per_unit=170
    )
    assert rec.current_minimum(read, SID, 5) == 85
    assert fees.infer_minimum([(50000, 2500, 5000)]) is None
    with pytest.raises(SAMError):
        fees.infer_minimum([(100, 83, 83), (100, 84, 84)])
    with pytest.raises(SAMError):
        fees.infer_minimum([(100, 100, 100), (1800, 90, 180)])


@pytest.mark.parametrize(
    "flag", ["--sell", "--grind", "--reset", "--list", "--sync-preview"]
)
def test_sync_is_separate(monkeypatch, flag):
    monkeypatch.setattr(cli.sys, "argv", ["sell_inventory.py", "--sync", flag])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2


def test_changed_page_total_leaves_journal_untouched():
    state.mark_pending(1)

    def read(section, n):
        return (
            page(section, [lot(1), lot(2)], 1, 3)
            if n == 1
            else page(section, [lot(3), lot(4)], 2, 4)
        )

    with pytest.raises(SAMError):
        rec.sync(read, SID, apply=True, sleep=lambda _: None)
    assert state.load_pending() == {1} and not state.load_listed()


def test_wrong_listing_owner_is_rejected():
    state.mark_pending(1)
    row = lot(1)
    row["listing"]["steamid_lister"] = "1"
    with pytest.raises(SAMError):
        rec.sync(lambda s, n: page(s, [row]), SID, apply=True)
    assert state.load_pending() == {1}


def test_history_from_other_inventory_cannot_mark_sold():
    state.mark_pending(1)
    row = lot(1)
    row["listing"]["asset"]["appid"] = 730
    assert (
        rec.sync(
            lambda s, n: page(s, [] if s == "activelistings" else [row]),
            SID,
            apply=True,
        )
        == 2
    )
    assert state.load_pending() == {1}
