"""Единые коды завершения для демо и бесплатного контента."""

from types import SimpleNamespace

import pytest

from app.demos import orchestrate as demos
from app.free_games import orchestrate as free_games


@pytest.mark.parametrize("orch", [demos, free_games])
@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"added": [1]}, 0),
        ({"refused": [1]}, 0),
        ({"error": [1]}, 1),
        ({"session_dead": True}, 1),
        ({"stalled": True, "deferred": [2]}, 1),
        ({"hit_cap": True}, 2),
        ({"rate_limited": True}, 2),
        ({"deferred": [2]}, 2),
        ({"added": [1], "refused": [2], "deferred": [3], "no_grant": True}, 2),
        ({"no_grant": True}, 2),
    ],
)
def test_license_exit_status(monkeypatch, orch, fields, expected):
    monkeypatch.setattr(orch, "discover", lambda **kw: [1, 2, 3])
    monkeypatch.setattr(
        orch, "add", lambda **kw: orch.licenses.AddResult(**fields)
    )
    monkeypatch.setattr(orch.report, "report_result", lambda **kw: None)
    assert (
        orch.run(
            do_add=True, list_only=False, limit=None, cfg=SimpleNamespace()
        )
        == expected
    )
