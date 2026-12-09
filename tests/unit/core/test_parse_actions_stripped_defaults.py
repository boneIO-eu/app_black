"""Actions saved without their default action value still parse.

The file keeps only what the user wrote, so ``action_output: toggle`` and
``action_cover: toggle`` are dropped on save, and a hot reload reads the file
without filling schema defaults back in. An action on a remote output or
cover then has no action value, and must still toggle rather than fail the
whole event section's reload.
"""

from __future__ import annotations

import sys
from unittest.mock import MagicMock

mock_gpiod = MagicMock()
sys.modules.setdefault("gpiod", mock_gpiod)
sys.modules.setdefault("gpiod.line", mock_gpiod.line)

from boneio.components.cover.remote import RemoteCoverOutput  # noqa: E402
from boneio.components.output.remote import RemoteOutputBase  # noqa: E402
from boneio.core.manager.manager import Manager  # noqa: E402


def _parse(action: dict) -> list:
    output = RemoteOutputBase(id="out_01", name="Out", device_id="other", output_id="o1",
                              remote_source="mqtt", event_bus=MagicMock(), message_bus=MagicMock())
    cover = RemoteCoverOutput(id="cov_01", name="Cov", device_id="other", cover_id="c1",
                              remote_source="mqtt", event_bus=MagicMock())
    manager = Manager.__new__(Manager)
    manager.sun = None
    manager.outputs = MagicMock()
    manager.outputs.get_output.side_effect = lambda i: output if i == "out_01" else None
    manager.covers = MagicMock()
    manager.covers.get_cover.side_effect = lambda i: cover if i == "cov_01" else None
    return manager.parse_actions("P9_16", {"single": [action]})["single"]


def test_remote_output_action_without_action_output_toggles() -> None:
    parsed = _parse({"action": "output", "boneio_output": "out_01"})
    assert parsed and parsed[0]["action_to_execute"] == "async_toggle"


def test_remote_cover_action_without_action_cover_toggles() -> None:
    parsed = _parse({"action": "cover", "boneio_cover": "cov_01"})
    assert parsed and parsed[0]["action_cover"] == "TOGGLE"




def test_unknown_action_type_is_logged_not_dropped_silently(caplog) -> None:
    import logging

    with caplog.at_level(logging.WARNING):
        parsed = _parse({"action": "remote_output", "remote_device": "esp", "output_id": "lamp"})
    assert parsed == []
    assert "remote_output" in caplog.text and "P9_16" in caplog.text
