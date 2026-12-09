"""Ночные задания проверяются только на подставных дочерних скриптах."""

from contextlib import contextmanager
from pathlib import Path

import pytest

from app import cookies, run_lock
from app.steam import steam_cm
from scripts import night_run as night


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "test project"
    root.mkdir()
    (root / "config.yaml").touch()
    monkeypatch.setattr(run_lock, "LOCK_ROOT", tmp_path / "locks")
    for steps in night.PLANS.values():
        for script, *flags in steps:
            path = root / "scripts" / script
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                f"""import os, sys
from pathlib import Path
if sys.argv[1:] == ['--help']:
    print({flags!r} and ' '.join({flags!r}) or 'usage')
    sys.exit(0)
assert sys.argv[1:] == {flags!r}
assert os.environ['SAM_UNATTENDED'] == '1'
assert sys.stdin.read() == ''
with Path('called').open('a') as f:
    print(Path(__file__).stem, file=f)
print('output')
print('diagnostic', file=sys.stderr)
sys.exit(int(os.environ.get('EXIT_' + Path(__file__).stem, 0)))
""",
                encoding="utf-8",
            )

    @contextmanager
    def awake():
        (root / "awake").touch()
        try:
            yield
        finally:
            (root / "awake").unlink()

    monkeypatch.setattr(night, "keep_awake", awake)
    return root


@pytest.mark.parametrize(
    ("mode", "codes", "expected", "count"),
    [
        ("night", {}, 0, 5),
        ("night", {"add_demos": 7, "farm_cards": 9}, 7, 5),
        ("night", {"fill_wishlist": 4}, 4, 5),
        ("night", {"farm_cards": 130}, 130, 3),
        ("recheck", {"farm_achievements": 3}, 3, 1),
    ],
)
def test_plan(repo, monkeypatch, mode, codes, expected, count):
    for name, code in codes.items():
        monkeypatch.setenv("EXIT_" + name, str(code))
    logs = repo / "logs"
    assert night.run(repo, mode, logs) == expected
    assert not (repo / "awake").exists()
    names = [Path(step[0]).stem for step in night.PLANS[mode][:count]]
    assert (repo / "called").read_text().splitlines() == names
    (folder,) = logs.iterdir()
    assert (
        (folder / "result.log").read_text().strip().endswith(f"END {expected}")
    )
    for name in names:
        assert (folder / (name + ".out")).read_text().strip() == "output"
        assert (folder / (name + ".err")).read_text().strip() == "diagnostic"


def test_check_never_runs_operations(repo):
    for mode in night.PLANS:
        assert night.run(repo, mode, repo / "logs", check_only=True) == 0
    assert not (repo / "called").exists()
    assert not (repo / "logs").exists()


def test_missing_last_step_prevents_any_work(repo):
    (repo / "scripts" / night.PLANS["night"][-1][0]).unlink()
    assert night.run(repo, "night", repo / "logs") == 1
    assert not (repo / "called").exists()


def test_other_plan_cannot_overlap(repo):
    with run_lock.library_lock("night"), pytest.raises(SystemExit):
        night.run(repo, "recheck", repo / "logs")
    assert not (repo / "called").exists()


def test_unattended_has_no_browser_or_password_prompt(monkeypatch):
    monkeypatch.setenv("SAM_UNATTENDED", "1")
    for name in (
        "_load_manual_cookie",
        "_web_refresh",
        "_jwt_from_refresh_token",
    ):
        monkeypatch.setattr(cookies, name, lambda: None)
    monkeypatch.setattr(
        cookies, "_playwright_login", lambda: pytest.fail("browser")
    )
    assert cookies.get_web_cookies("") is None

    def login(username, *, interactive, token_only):
        assert not interactive and token_only
        return None

    monkeypatch.setattr(steam_cm, "_cm_login", login)
    with steam_cm.cm_session() as client:
        assert client is None


def test_closed_window_skips_every_step(repo, monkeypatch):
    monkeypatch.setattr(night, "deadline", lambda *_: None)
    result = night.run(repo, "night", repo / "logs", window=(120, 660))
    assert result == 124
    assert not (repo / "called").exists()


def test_deadline_stops_queue_and_records_result(repo, monkeypatch):
    monkeypatch.setattr(night, "deadline", lambda *_: night.time.time() + 3600)
    monkeypatch.setenv("EXIT_farm_cards", "124")
    result = night.run(repo, "night", repo / "logs", window=(120, 660))
    assert result == 124
    assert (repo / "called").read_text().splitlines() == [
        "add_demos",
        "add_free_content",
        "farm_cards",
    ]
    (log,) = (repo / "logs").glob("*/result.log")
    assert "TIME LIMIT" in log.read_text()
    assert not (repo / "awake").exists()


def test_shared_window_redistributes_and_continues_after_cards(
    repo, monkeypatch
):
    now = [1000.0]
    ends = []
    names = []
    monkeypatch.setattr(night, "deadline", lambda *_: 10000.0)
    from types import SimpleNamespace

    monkeypatch.setattr(night, "time", SimpleNamespace(time=lambda: now[0]))

    def timed(args, root, env, out, err, end):
        names.append(Path(args[0]).stem)
        ends.append(end)
        if names[-1] == "farm_cards":
            now[0] = end
            return 124
        now[0] += 100
        return 0

    monkeypatch.setattr(night, "run_timed", timed)
    assert (
        night.run(
            repo, "night", repo / "logs", window=(120, 660), share_window=True
        )
        == 2
    )
    assert names == [
        "add_demos",
        "add_free_content",
        "fill_wishlist",
        "farm_cards",
        "boost_playtime",
    ]
    assert ends == [2800, 3325, 1200 + 8800 / 3, 5650, 10000]
    log = next((repo / "logs").glob("*/result.log")).read_text()
    assert "PLAN shared" in log and "STEP LIMIT cards/farm_cards.py" in log
    assert log.strip().endswith("END 2")


@pytest.mark.parametrize(
    ("codes", "expected"),
    [
        ([0] * 5, 0),
        ([2, 1, 0, 0, 0], 1),
        ([0, 0, 0, 124, 124], 124),
        ([124, 130], 130),
    ],
)
def test_shared_outcomes(repo, monkeypatch, codes, expected):
    monkeypatch.setattr(night, "deadline", lambda *_: night.time.time() + 3600)
    pending = list(codes)
    monkeypatch.setattr(night, "run_timed", lambda *a: pending.pop(0))
    assert (
        night.run(
            repo, "night", repo / "logs", window=(120, 660), share_window=True
        )
        == expected
    )
    assert not pending


def test_shared_requires_timed_night(repo):
    with pytest.raises(ValueError):
        night.run(repo, "night", repo / "logs", share_window=True)
    with pytest.raises(ValueError):
        night.run(
            repo, "recheck", repo / "logs", window=(120, 660), share_window=True
        )
