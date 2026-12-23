"""The MQTT reference of a cover group offers tilt topics only while the group tilts."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from boneio.webui.routes.mqtt_reference import get_mqtt_reference


def manager_with(cover, publish_own=True):
    return SimpleNamespace(
        _message_bus=MagicMock(), _topic_prefix="boneio",
        covers=SimpleNamespace(get_controllable=lambda _id: cover),
        _config_helper=SimpleNamespace(topic_prefix="boneio", publish_own=publish_own),
    )


async def reference(has_tilt, **manager):
    group = SimpleNamespace(is_group=True, has_tilt=has_tilt, set_tilt=lambda: None, _name="G")
    return await get_mqtt_reference("cover", "g", manager_with(group, **manager))


async def test_group_without_tilt_has_no_tilt_topics():
    assert "tilt" not in str(await reference(False))


async def test_group_with_tilt_has_tilt_topics():
    assert "tilt" in str(await reference(True))


async def test_states_kept_off_the_broker_are_not_offered_as_topics():
    published, kept = await reference(True), await reference(True, publish_own=False)
    assert published["subscribe"] and published["states_published"] is True
    assert kept["subscribe"] == [] and kept["states_published"] is False
    assert kept["publish"] == published["publish"]  # commands work either way
