"""Ограничение времени отдельного шага и его дочерних процессов в Windows."""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import BinaryIO

import win32job

GRACE = 60


def parse_window(value: str) -> tuple[int, int]:
    try:
        start, end = (datetime.strptime(t, "%H:%M") for t in value.split("-"))
        if start < end:
            return start.hour * 60 + start.minute, end.hour * 60 + end.minute
    except ValueError:
        pass
    raise argparse.ArgumentTypeError(
        "Ожидается интервал одних суток, например 02:00-11:00"
    )


def deadline(window: tuple[int, int], now: datetime) -> float | None:
    start, end = window
    if not start <= now.hour * 60 + now.minute < end:
        return None
    return now.replace(
        hour=end // 60, minute=end % 60, second=0, microsecond=0
    ).timestamp()


# У каждого шага своя скрытая консоль. Ctrl+C касается только этой консоли.
# Сам интерпретатор входит в Job Object до запуска скрипта. В venv PID
# внешнего python.exe может принадлежать только процессу-посреднику.
_CHILD = """
import runpy, sys, threading, time, win32api, win32job
job = win32job.OpenJobObject(win32job.JOB_OBJECT_ASSIGN_PROCESS, False, sys.argv[1])
try:
    win32job.AssignProcessToJobObject(job, win32api.GetCurrentProcess())
finally:
    job.Close()
stop = float(sys.argv[2])
sys.argv = sys.argv[3:]
delay = stop - time.time()
if delay <= 0:
    sys.exit(124)
timer = threading.Timer(delay, win32api.GenerateConsoleCtrlEvent, args=(0, 0))
timer.daemon = True
timer.start()
try:
    runpy.run_path(sys.argv[0], run_name='__main__')
finally:
    timer.cancel()
"""


def run_timed(
    args: list[str],
    root: Path,
    env: dict[str, str],
    out: BinaryIO,
    err: BinaryIO,
    end: float,
    *,
    grace: float = GRACE,
) -> int:
    if time.time() >= end - grace:
        return 124
    name = "sam-night-" + uuid.uuid4().hex
    job = win32job.CreateJobObject(None, name)
    try:
        kind = win32job.JobObjectExtendedLimitInformation
        limits = win32job.QueryInformationJobObject(job, kind)
        limits["BasicLimitInformation"]["LimitFlags"] |= (
            win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )
        win32job.SetInformationJobObject(job, kind, limits)
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = subprocess.SW_HIDE
        with subprocess.Popen(
            [sys.executable, "-c", _CHILD, name, str(end - grace), *args],
            cwd=root,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            creationflags=subprocess.CREATE_NEW_CONSOLE,
            startupinfo=startup,
        ) as process:
            try:
                while (remaining := end - time.time()) > 0:
                    try:
                        code = process.wait(timeout=min(remaining, 5))
                        return 124 if time.time() >= end - grace else code
                    except subprocess.TimeoutExpired:
                        continue
                win32job.TerminateJobObject(job, 124)
                return 124
            except BaseException:
                # Не дать Popen.__exit__ ждать незапущенный или зависший шаг.
                win32job.TerminateJobObject(job, 124)
                process.kill()
                raise
    finally:
        job.Close()
