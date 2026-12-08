"""Общее для CLI-скриптов `scripts/`."""

from __future__ import annotations

import argparse
import math
from collections.abc import Sequence


def casefold_options(argv: Sequence[str]) -> list[str]:
    """Имена длинных флагов — в нижний регистр: `--DLC`, `--Dlc` → `--dlc`.

    Значения не трогаются: в `--interval 0.5` значение — отдельный аргумент,
    а в `--name=Foo` меняется только часть до «=». Всё после `--` остаётся
    как есть.
    """
    out: list[str] = []
    passthrough = False
    for arg in argv:
        if passthrough or not arg.startswith("--"):
            out.append(arg)
            continue
        if arg == "--":
            passthrough = True
            out.append(arg)
            continue
        name, sep, value = arg.partition("=")
        out.append(name.lower() + sep + value)
    return out


def nonnegative_int(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("лимит должен быть не меньше нуля")
    return number


def interval_seconds(value: str) -> float:
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise argparse.ArgumentTypeError(
            "нужен конечный неотрицательный интервал"
        )
    return number
