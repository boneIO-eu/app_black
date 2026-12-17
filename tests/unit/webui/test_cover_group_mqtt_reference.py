"""The MQTT reference of a cover group offers tilt topics only while the group tilts."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from boneio.webui.routes.mqtt_reference import get_mqtt_reference


def manager_with(cover):
    return SimpleNamespace(
        _message_bus=MagicMock(), _topic_prefix="boneio",
        covers=SimpleNamespace(get_controllable=lambda _id: cover),
        _config_helper=SimpleNamespace(topic_prefix="boneio"),
    )


async def reference(has_tilt):
    group = SimpleNamespace(is_group=True, has_tilt=has_tilt, set_tilt=lambda: None, _name="G")
    return await get_mqtt_reference("cover", "g", manager_with(group))


async def test_group_without_tilt_has_no_tilt_topics():
    assert "tilt" not in str(await reference(False))


async def test_group_with_tilt_has_tilt_topics():
    assert "tilt" in str(await reference(True))
