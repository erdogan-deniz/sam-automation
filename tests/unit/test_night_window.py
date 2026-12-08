import argparse
import os
import time
from datetime import datetime

import psutil
import pytest

from app.night_window import deadline, parse_window, run_timed


def test_window_is_one_local_day_with_exclusive_end():
    window = parse_window("02:00-11:00")
    start = datetime(2026, 12, 9, 2)
    end = start.replace(hour=11)
    assert deadline(window, start) == end.timestamp()
    assert (
        deadline(window, start.replace(hour=10, minute=59)) == end.timestamp()
    )
    assert deadline(window, start.replace(hour=1, minute=59)) is None
    assert deadline(window, end) is None


@pytest.mark.parametrize(
    "value", ["11:00-02:00", "02:00-02:00", "02:00-25:00", "bad"]
)
def test_bad_window(value):
    with pytest.raises(argparse.ArgumentTypeError):
        parse_window(value)


def execute(root, body, seconds, grace):
    script = root / "test step.py"
    script.write_text(body, encoding="utf-8")
    with (root / "out").open("wb") as out, (root / "err").open("wb") as err:
        code = run_timed(
            [str(script), "flag"],
            root,
            dict(os.environ),
            out,
            err,
            time.time() + seconds,
            grace=grace,
        )
    return code, (root / "err").read_text(errors="replace")


def test_normal_exit_and_arguments(tmp_path):
    code, err = execute(
        tmp_path,
        "import sys; assert sys.argv[1:]==['flag']; sys.exit(7)",
        20,
        1,
    )
    assert code == 7, err


def test_no_start_during_cleanup(tmp_path):
    code, err = execute(tmp_path, "open('unexpected','w').close()", 1, 2)
    assert code == 124, err
    assert not (tmp_path / "unexpected").exists()


def test_deadline_allows_cleanup(tmp_path):
    code, err = execute(
        tmp_path,
        """
import time
try:
    time.sleep(90)
except KeyboardInterrupt:
    open('cleaned','w').close()
    raise SystemExit(130)
""",
        10,
        6,
    )
    assert code == 124, err
    assert (tmp_path / "cleaned").exists(), err


def test_hard_stop_covers_descendants(tmp_path):
    code, err = execute(
        tmp_path,
        """
import signal,subprocess,sys,time
from pathlib import Path
signal.signal(signal.SIGINT,signal.SIG_IGN)
child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(40)'],creationflags=subprocess.CREATE_NO_WINDOW)
Path('pid').write_text(str(child.pid))
time.sleep(40)
""",
        6,
        2,
    )
    assert code == 124, err
    pid = int((tmp_path / "pid").read_text())
    for _ in range(40):
        if not psutil.pid_exists(pid):
            break
        time.sleep(0.05)
    assert not psutil.pid_exists(pid)
