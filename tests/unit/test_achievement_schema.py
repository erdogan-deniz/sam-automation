"""Тесты achievement_schema — названия достижений из локальной схемы Steam."""

from __future__ import annotations

from pathlib import Path

import vdf

from app.sam.achievement_schema import achievement_labels


def _write_schema(steam: Path, appid: int, stats: dict) -> None:
    folder = steam / "appcache" / "stats"
    folder.mkdir(parents=True)
    schema = {str(appid): {"stats": stats, "version": "2"}}
    (folder / f"UserGameStatsSchema_{appid}.bin").write_bytes(
        vdf.binary_dumps(schema)
    )


def _achievement(api_name: str, name: dict, desc: dict) -> dict:
    return {
        "name": api_name,
        "display": {
            "name": {"token": f"{api_name}_NAME", **name},
            "desc": {"token": f"{api_name}_DESC", **desc},
        },
    }


def test_labels_cover_every_language(tmp_path):
    _write_schema(
        tmp_path,
        77,
        {
            "430": {
                "type": "ACHIEVEMENTS",
                "bits": {
                    "0": _achievement(
                        "ACH_ONE",
                        {"english": "One", "russian": "Один"},
                        {"english": "First", "russian": "Первое"},
                    ),
                    "1": _achievement(
                        "ACH_TWO",
                        {"english": "Two"},
                        {"english": "Second"},
                    ),
                },
            }
        },
    )

    names, descs = achievement_labels(str(tmp_path), 77, "ACH_ONE")

    assert names == {"One", "Один"}  # токен ACH_ONE_NAME в названия не входит
    assert descs == {"First", "Первое"}


def test_labels_look_through_every_stat_block(tmp_path):
    _write_schema(
        tmp_path,
        77,
        {
            "1": {"type": "INT", "name": "kills"},  # без bits — пропускается
            "2": {
                "type": "ACHIEVEMENTS",
                "bits": {
                    "0": _achievement(
                        "ACH_A", {"english": "A"}, {"english": "a"}
                    )
                },
            },
            "3": {
                "type": "ACHIEVEMENTS",
                "bits": {
                    "0": _achievement(
                        "ACH_B", {"english": "B"}, {"english": "b"}
                    )
                },
            },
        },
    )

    assert achievement_labels(str(tmp_path), 77, "ACH_B") == ({"B"}, {"b"})


def test_unknown_achievement_gives_empty_labels(tmp_path):
    _write_schema(
        tmp_path,
        77,
        {
            "2": {
                "type": "ACHIEVEMENTS",
                "bits": {
                    "0": _achievement(
                        "ACH_A", {"english": "A"}, {"english": "a"}
                    )
                },
            }
        },
    )

    assert achievement_labels(str(tmp_path), 77, "ACH_NOPE") == (set(), set())


def test_missing_schema_file_gives_empty_labels(tmp_path):
    assert achievement_labels(str(tmp_path), 77, "ACH_A") == (set(), set())


def test_no_steam_path_gives_empty_labels():
    assert achievement_labels(None, 77, "ACH_A") == (set(), set())


def test_broken_schema_file_gives_empty_labels(tmp_path):
    folder = tmp_path / "appcache" / "stats"
    folder.mkdir(parents=True)
    (folder / "UserGameStatsSchema_77.bin").write_bytes(b"\x00\x01not a schema")

    assert achievement_labels(str(tmp_path), 77, "ACH_A") == (set(), set())
