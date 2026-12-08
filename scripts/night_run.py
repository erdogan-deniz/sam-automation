"""Последовательный запуск SAM из планировщика Windows."""

from __future__ import annotations

import argparse
import ctypes
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.cli import casefold_options
from app.night_window import GRACE, deadline, parse_window, run_timed
from app.run_lock import library_lock

ROOT = Path(__file__).resolve().parents[1]
PLANS = {
    "night": (
        ("library/add_demos.py", "--add"),
        ("library/add_free_content.py", "--add"),
        ("cards/farm_cards.py",),
        ("playtime/boost_playtime.py",),
        ("library/fill_wishlist.py", "--add"),
    ),
    "recheck": (("achievements/farm_achievements.py", "--retry-done"),),
}


@contextmanager
def keep_awake():
    # ES_CONTINUOUS | ES_SYSTEM_REQUIRED. Блокировка экрана остаётся доступной.
    set_state = ctypes.windll.kernel32.SetThreadExecutionState
    set_state.argtypes = [ctypes.c_uint32]
    set_state.restype = ctypes.c_uint32
    previous = set_state(0x80000001)
    if not previous:
        raise OSError("Windows не разрешила удерживать компьютер от сна")
    try:
        yield
    finally:
        if not set_state(previous):
            raise OSError("Не удалось восстановить режим сна")


def check_plan(root, plan):
    if not (root / "config.yaml").is_file():
        raise FileNotFoundError(root / "config.yaml")
    for script, *flags in plan:
        path = root / "scripts" / script
        if not path.is_file():
            raise FileNotFoundError(path)
        # Только справка. Рабочие флаги в дочерний процесс не передаются.
        help_text = subprocess.check_output(
            [sys.executable, "-B", str(path), "--help"],
            cwd=root,
            stdin=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
            timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        options = {word.strip(b"[],") for word in help_text.split()}
        if any(flag.encode("ascii") not in options for flag in flags):
            raise ValueError(f"Проверьте параметры запуска {script}")


def run(root, mode, log_dir, *, check_only=False, window=None):
    plan = PLANS[mode]
    with library_lock("night"):
        if check_only:
            check_plan(root, plan)
            print(
                f"Проверена справка для {len(plan)} шагов. Рабочие команды не запускались."
            )
            return 0

        folder = log_dir / (
            datetime.now().strftime("%Y%m%d-%H%M%S-%f") + "-" + mode
        )
        folder.mkdir(parents=True)
        summary = folder / "result.log"

        def record(message):
            with summary.open("a", encoding="utf-8") as stream:
                print(
                    datetime.now().isoformat(timespec="seconds"),
                    message,
                    file=stream,
                )

        record(f"START {mode}")
        result = 0
        try:
            end = deadline(window, datetime.now()) if window else None
            if window and (end is None or time.time() >= end - GRACE):
                record("OUTSIDE WINDOW")
                record("END 124")
                return 124
            if end is not None:
                record(f"STOP BY {datetime.fromtimestamp(end).isoformat()}")
            check_plan(root, plan)
            env = dict(os.environ, SAM_UNATTENDED="1", PYTHONIOENCODING="utf-8")
            with keep_awake():
                for script, *flags in plan:
                    name = Path(script).stem
                    record(f"RUN {script}")
                    with (
                        (folder / f"{name}.out").open("wb") as out,
                        (folder / f"{name}.err").open("wb") as err,
                    ):
                        args = [str(root / "scripts" / script), *flags]
                        if end is not None:
                            code = run_timed(args, root, env, out, err, end)
                        else:
                            code = subprocess.run(
                                [sys.executable, *args],
                                cwd=root,
                                env=env,
                                stdin=subprocess.DEVNULL,
                                stdout=out,
                                stderr=err,
                                creationflags=subprocess.CREATE_NO_WINDOW,
                                check=False,
                            ).returncode
                    record(f"EXIT {script} {code}")
                    # Независимые шаги продолжаем, первую ошибку сохраняем.
                    if end is not None and code == 124:
                        record("TIME LIMIT")
                        result = 124
                        break
                    if code in (130, 0xC000013A, -1073741510):
                        result = 130
                        break
                    result = result or code
        except KeyboardInterrupt:
            result = 130
        except Exception as exc:
            record(f"ERROR {type(exc).__name__}: {exc}")
            result = result or 1
        record(f"END {result}")
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=PLANS)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Проверить пути и справку без операций в Steam",
    )
    parser.add_argument(
        "--window",
        type=parse_window,
        help="Время работы по местным часам Windows, например 02:00-11:00",
    )
    parser.add_argument("--log-dir", type=Path, default=ROOT / "logs" / "night")
    args = parser.parse_args(casefold_options(sys.argv[1:]))
    return run(
        ROOT, args.mode, args.log_dir, check_only=args.check, window=args.window
    )


if __name__ == "__main__":
    raise SystemExit(main())
