"""MCP on a Zigbee2MQTT bridge: discovering one, adding it, and what an agent is told.

The fixtures of test_mcp.py: the MCP router behind the real auth middleware,
a config file on disk, and a mocked running manager.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import yaml

from boneio.core.auth.api_keys import KeyScope
from boneio.webui.routes import mcp as mcp_routes
from boneio.webui.routes import proposals as proposal_routes
from tests.unit.webui import test_mcp
from tests.unit.webui.test_mcp import _call, _key, _rpc, _text

device = test_mcp.device
neighbours = test_mcp.neighbours

PLUG = "0x00158d0001a2b3c4"


def _seen(device, *bases):
    device.state.manager.remote_devices.zigbee2mqtt_bridge_seen.side_effect = lambda b: b in bases


def test_the_add_tool_takes_a_zigbee2mqtt_bridge_by_its_base_topic(device):
    listed = _rpc(device, _key(device, KeyScope.PROPOSE), "tools/list",
                  headers={"MCP-Protocol-Version": "2025-06-18"}).json()["result"]["tools"]
    tool = next(t for t in listed if t["name"] == "boneio_add_discovered_device")
    assert "zigbee2mqtt" in tool["inputSchema"]["properties"]["kind"]["enum"]
    assert "base_topic" in tool["inputSchema"]["properties"]


def test_a_write_key_adds_a_bridge_seen_on_the_broker(neighbours):
    _seen(neighbours, "zigbee2mqtt")
    reply = _call(neighbours, _key(neighbours, KeyScope.WRITE), "boneio_add_discovered_device",
                  kind="zigbee2mqtt", base_topic="zigbee2mqtt")
    assert reply["result"]["isError"] is False, _text(reply)
    stored = yaml.safe_load(neighbours.config_file.read_text(encoding="utf-8"))
    added = stored["remote_devices"][-1]
    assert added == {"id": "zigbee2mqtt", "name": "Zigbee2MQTT", "protocol": "zigbee2mqtt",
                     "device_type": "zigbee2mqtt", "zigbee2mqtt": {"base_topic": "zigbee2mqtt"}}
    assert stored["remote_devices"][0]["esphome_api"]["password"] == "s3cret"  # the neighbour keeps it


def test_a_propose_key_files_the_bridge_for_approval(neighbours):
    _seen(neighbours, "garage")
    reply = _call(neighbours, _key(neighbours, KeyScope.PROPOSE), "boneio_add_discovered_device",
                  kind="zigbee2mqtt", base_topic="garage", name="Zigbee garaż")
    assert reply["result"]["isError"] is False, _text(reply)
    (pending,) = proposal_routes._store().list()
    assert pending.data[-1]["zigbee2mqtt"] == {"base_topic": "garage"}
    assert (pending.data[-1]["id"], pending.data[-1]["name"]) == ("zigbee_garaz", "Zigbee garaż")
    assert "zigbee2mqtt" not in neighbours.config_file.read_text(encoding="utf-8")


def test_a_bridge_nobody_has_seen_is_not_added(neighbours):
    _seen(neighbours)
    reply = _call(neighbours, _key(neighbours, KeyScope.WRITE), "boneio_add_discovered_device",
                  kind="zigbee2mqtt", base_topic="anything/chatty")
    assert reply["result"]["isError"] is True and "bridge/state" in _text(reply)


def test_a_bridge_already_configured_is_refused(neighbours):
    _seen(neighbours, "zigbee2mqtt")
    token = _key(neighbours, KeyScope.WRITE)
    _call(neighbours, token, "boneio_add_discovered_device", kind="zigbee2mqtt", name="Pierwszy")
    reply = _call(neighbours, token, "boneio_add_discovered_device", kind="zigbee2mqtt", name="Drugi")
    assert reply["result"]["isError"] is True and "already configured" in _text(reply)


def test_discovery_lists_bridges_to_add_and_the_entities_of_configured_ones(device):
    from boneio.core.remote.base import RemoteDeviceProtocol

    remote = device.state.manager.remote_devices
    remote.autodiscovered_to_dict.return_value = {}
    remote.get_managed_by_devices.return_value = {}
    remote.zigbee2mqtt_proposals.return_value = [{"kind": "zigbee2mqtt", "base_topic": "garage", "online": True}]
    bridge = SimpleNamespace(protocol=RemoteDeviceProtocol.ZIGBEE2MQTT, to_dict=lambda: {
        "id": "zigbee", "name": "Zigbee", "protocol": "zigbee2mqtt", "base_topic": "zigbee2mqtt",
        "bridge_online": True,
        "devices": [{"ieee": PLUG, "friendly_name": "plug", "available": True, "entities": [
            {"key": f"{PLUG}/state", "kind": "switch", "property": "state", "diagnostic": False},
            {"key": f"{PLUG}/linkquality", "kind": "numeric", "property": "linkquality", "diagnostic": True},
        ]}]})
    remote.get_all_available_devices.return_value = {"zigbee": bridge}
    found = json.loads(_text(_call(device, _key(device, KeyScope.READ), "boneio_discover_devices")))
    assert found["zigbee2mqtt_bridges"] == [{"kind": "zigbee2mqtt", "base_topic": "garage", "online": True}]
    (configured,) = found["zigbee2mqtt"]
    (plug,) = configured["devices"]
    # Diagnostics are left out for the agent; each entity says whether an entry points at it.
    assert [e["key"] for e in plug["entities"]] == [f"{PLUG}/state"]
    assert plug["entities"][0]["entry"] is None


def test_the_instructions_name_the_one_way_to_a_remote_output():
    text = mcp_routes.INSTRUCTIONS
    assert "remote_outputs" in text and "IEEE" in text and "threshold" in text


def test_an_action_on_an_output_not_there_yet_tells_the_agent_to_add_the_entry_first(device):
    device.state.manager.outputs.get_output.return_value = None
    device.state.manager.outputs.get_output_group.return_value = None
    event = [{"id": "in_01", "boneio_input": "IN_01",
              "actions": {"single": [{"action": "output", "boneio_output": "gniazdko", "action_output": "TOGGLE"}]}}]
    reply = _call(device, _key(device, KeyScope.PROPOSE), "boneio_validate", section="event", data=event)
    text = _text(reply)
    assert "no output or output group 'gniazdko'" in text
    assert "remote_outputs entry first" in text and "approved" in text


async def test_the_first_bridge_is_found_and_added_on_a_controller_with_no_remote_devices(neighbours):
    from boneio.core.manager.remote import RemoteDeviceManager

    class Bus:
        def __init__(self):
            self.listeners = {}

        async def subscribe_and_listen(self, topic, callback, *, retain_aware=False):
            self.listeners[topic] = callback

    bus = Bus()
    remote = RemoteDeviceManager(message_bus=bus)  # as the runner builds it with nothing configured
    await remote.initialize(delay_seconds=0)
    await bus.listeners["+/bridge/state"]("zigbee2mqtt/bridge/state", '{"state": "online"}')
    neighbours.state.manager.remote_devices = remote
    token = _key(neighbours, KeyScope.WRITE)
    found = json.loads(_text(_call(neighbours, token, "boneio_discover_devices")))
    assert found["zigbee2mqtt_bridges"] == [{"kind": "zigbee2mqtt", "base_topic": "zigbee2mqtt", "online": True}]
    reply = _call(neighbours, token, "boneio_add_discovered_device", kind="zigbee2mqtt")
    assert reply["result"]["isError"] is False, _text(reply)
    stored = yaml.safe_load(neighbours.config_file.read_text(encoding="utf-8"))
    assert stored["remote_devices"][-1]["zigbee2mqtt"] == {"base_topic": "zigbee2mqtt"}


def test_a_polish_name_keeps_its_letters_in_the_id():
    from boneio.webui.routes.remote_add import _slug

    assert _slug("Łazienka - żółć") == "lazienka_zolc"


def test_a_bridge_under_the_controllers_discovery_prefix_is_not_added(neighbours):
    neighbours.state.manager.config_helper.ha_discovery_prefix = "ha"
    _seen(neighbours, "ha/zigbee")
    reply = _call(neighbours, _key(neighbours, KeyScope.WRITE), "boneio_add_discovered_device",
                  kind="zigbee2mqtt", base_topic="ha/zigbee")
    assert reply["result"]["isError"] is True and "ha/" in _text(reply)
    assert "ha/zigbee" not in neighbours.config_file.read_text(encoding="utf-8")


def test_the_instructions_send_a_read_key_to_the_paste_card():
    text = mcp_routes.INSTRUCTIONS
    assert "only reads" in text and "Settings > Access > AI proposals" in text
