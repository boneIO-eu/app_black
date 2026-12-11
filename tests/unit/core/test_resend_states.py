"""Manager.resend_states: every state goes out again, output groups included."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from boneio.components.group.output_group import OutputGroup
from boneio.core.manager.manager import Manager


def _manager_with(bus: MagicMock, groups: dict) -> MagicMock:
    fake = MagicMock()
    fake._config_helper.topic_prefix = "boneio"
    fake._message_bus = bus
    fake.canopen = None
    fake.outputs.get_all_outputs.return_value = {}
    fake.outputs.get_all_output_groups.return_value = groups
    fake.covers.get_all_covers.return_value = {}
    fake.virtual_switches.republish_states = AsyncMock()
    fake._republish_sensor_states_mqtt = AsyncMock()
    return fake


async def test_resend_states_says_online_then_sends_everything():
    fake = SimpleNamespace(
        _config_helper=SimpleNamespace(topic_prefix="boneio/blk0001"),
        send_message=MagicMock(),
        _resend_all_states=AsyncMock(),
    )
    await Manager.resend_states(fake)
    fake.send_message.assert_called_once_with(topic="boneio/blk0001/state", payload="online", retain=True)
    fake._resend_all_states.assert_awaited_once()


async def test_group_states_are_resent():
    group = MagicMock()
    group.async_send_state = AsyncMock()
    fake = _manager_with(MagicMock(), {"group_1": group})

    await Manager._resend_all_states(fake)

    group.async_send_state.assert_awaited_once()


async def test_both_resend_paths_put_a_group_on_its_group_topic():
    bus = MagicMock()
    group = OutputGroup(members=[], id="group_1", name="G", event_bus=MagicMock(), topic_prefix="boneio", message_bus=bus)
    fake = _manager_with(bus, {"group_1": group})

    await Manager._resend_all_states(fake)
    await Manager.republish_all_entity_states(fake)

    sent = [c.kwargs for c in bus.send_message.call_args_list]
    assert sent == [{"topic": "boneio/group/group_1", "payload": {"state": "OFF"}, "retain": True}] * 2
