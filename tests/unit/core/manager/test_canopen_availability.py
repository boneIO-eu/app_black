"""Home Assistant sees when an Edge Input 4 module is offline.

A module is online while its heartbeat keeps coming: within three heartbeat
periods, never less than 5 s. Its inputs in HA carry a second availability
topic, ``<prefix>/can/<serial>/state``, next to the controller's own.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from boneio.core.manager.canopen import CANopenManager
from boneio.core.manager.remote_input_registrar import RemoteInputRegistrar
from boneio.core.remote.can import EdgeInput4Device
from boneio.hardware.can.node import NodeKind
from boneio.integration.homeassistant import ha_event_availabilty_message

TOPIC = "boneio/can/a83c6b64/state"


def setup(heartbeat_ms: int = 1000):
    device = EdgeInput4Device(id="ein4_hall", name="Hall", serial=0xA83C6B64)
    manager = MagicMock()
    manager.config_helper.topic_prefix = "boneio"
    manager.remote_devices.get_all_devices.return_value = {"ein4_hall": device}
    mgr = CANopenManager(manager=manager, config={"enabled": True, "node_id": 1, "mode": "master"})
    mgr._on_heartbeat(3, "OPERATIONAL")
    node = mgr.nodes[3]
    node.serial, node.heartbeat_ms, node.input_states = "a83c6b64", heartbeat_ms, [0, 0, 0, 0]
    mgr._set_kind(node, NodeKind.EDGE_INPUT4)
    manager.message_bus.send_message.reset_mock()
    return mgr, node, device, manager.message_bus.send_message


def published(send) -> list:
    return [(c.kwargs["topic"], c.kwargs["payload"]) for c in send.call_args_list]


def test_recognised_module_is_announced_online():
    device = EdgeInput4Device(id="ein4_hall", name="Hall", serial=0xA83C6B64)
    manager = MagicMock()
    manager.config_helper.topic_prefix = "boneio"
    manager.remote_devices.get_all_devices.return_value = {"ein4_hall": device}
    mgr = CANopenManager(manager=manager, config={"enabled": True, "node_id": 1, "mode": "master"})
    mgr._on_heartbeat(3, "OPERATIONAL")
    node = mgr.nodes[3]
    node.serial, node.heartbeat_ms, node.input_states = "a83c6b64", 1000, [0, 0, 0, 0]
    mgr._set_kind(node, NodeKind.EDGE_INPUT4)
    send = manager.message_bus.send_message
    assert published(send) == [(TOPIC, "online")]
    assert send.call_args.kwargs["retain"] is True


def test_module_goes_offline_after_three_heartbeats():
    mgr, node, device, send = setup(heartbeat_ms=3000)
    last = node.last_seen
    mgr._check_module_availability(last + 8.9)
    assert device.is_online and published(send) == []
    mgr._check_module_availability(last + 9.1)
    assert not device.is_online
    assert published(send) == [(TOPIC, "offline")]


def test_minimum_timeout_five_seconds():
    mgr, node, device, send = setup(heartbeat_ms=1000)
    last = node.last_seen
    mgr._check_module_availability(last + 4.9)
    assert device.is_online
    mgr._check_module_availability(last + 5.1)
    assert not device.is_online


def test_heartbeat_zero_means_always_online():
    mgr, node, device, send = setup(heartbeat_ms=0)
    mgr._check_module_availability(node.last_seen + 3600)
    assert device.is_online and published(send) == []


def test_back_online_publishes_online():
    mgr, node, device, send = setup()
    mgr._check_module_availability(node.last_seen + 10)
    mgr._on_heartbeat(3, "OPERATIONAL")
    mgr._check_module_availability(node.last_seen + 0.1)
    assert device.is_online
    assert published(send) == [(TOPIC, "offline"), (TOPIC, "online")]


def test_offline_published_once():
    mgr, node, device, send = setup()
    mgr._check_module_availability(node.last_seen + 10)
    mgr._check_module_availability(node.last_seen + 11)
    assert published(send) == [(TOPIC, "offline")]


async def test_can_input_discovery_has_the_module_availability_topic():
    manager = MagicMock()
    manager.canopen.handles_modules = True
    manager.parse_actions.return_value = {}
    manager.config_helper.topic_prefix = "boneio"
    discovery = MagicMock()
    registrar = RemoteInputRegistrar(manager, ha_discovery_fn=discovery)
    devices = MagicMock()
    devices.get_device.return_value = EdgeInput4Device(id="ein4_hall", name="Hall", serial=0xA83C6B64)
    registrar.register_all({}, devices, [
        {"id": "hall_2", "remote_source": "can", "device_id": "ein4_hall", "input_id": "2", "mode": "event",
         "show_in_ha": True},
    ])
    assert discovery.call_args.kwargs["extra_availability_topic"] == TOPIC
    assert not discovery.call_args.kwargs.get("mqtt_sequences")


def test_event_payload_with_two_availability_topics():
    helper = MagicMock()
    helper.topic_prefix = "boneio"
    helper.ha_child_devices = False
    msg = ha_event_availabilty_message(
        id="hall_2", name="Hall 2", config_helper=helper,
        availability=[{"topic": "boneio/state"}, {"topic": TOPIC}], availability_mode="all",
    )
    assert msg["availability"] == [{"topic": "boneio/state"}, {"topic": TOPIC}]
    assert msg["availability_mode"] == "all"
    assert msg["event_types"] == ["single", "double", "long"]


def test_input_manager_passes_extra_availability(monkeypatch):
    from boneio.core.manager import inputs as inputs_module

    captured = {}

    def fake_event_message(**kwargs):
        captured.update(kwargs)
        return {}

    monkeypatch.setattr(inputs_module, "ha_event_availabilty_message", fake_event_message)
    im = inputs_module.InputManager.__new__(inputs_module.InputManager)
    im._manager = MagicMock()
    im._manager._config_helper.topic_prefix = "boneio"
    im._publish_input_ha_discovery(ha_type="event", input_id="hall_2", name="Hall 2",
                                   extra_availability_topic=TOPIC)
    assert captured["availability"] == [{"topic": "boneio/state"}, {"topic": TOPIC}]
    assert captured["availability_mode"] == "all"



async def test_resent_discovery_keeps_module_topic_and_triple():
    """send_ha_autodiscovery (HA restart) must not drop what registration set."""
    from boneio.components.input.remote.can import CANInput
    from boneio.core.manager import inputs as inputs_module

    inp = CANInput(device_id="ein4_hall", sensor_id="2", id="hall_2", name="Hall 2", event_bus=MagicMock(),
                   actions={}, mode="event", enable_triple_click=True, show_in_ha=True,
                   availability_topic=TOPIC)
    im = inputs_module.InputManager.__new__(inputs_module.InputManager)
    im._inputs = {"hall_2": inp}
    im._publish_input_ha_discovery = MagicMock()
    await im.send_ha_autodiscovery()
    kwargs = im._publish_input_ha_discovery.call_args.kwargs
    assert kwargs["extra_availability_topic"] == TOPIC
    assert kwargs["enable_triple_click"] is True


def test_a_module_not_configured_publishes_no_availability_until_added():
    """Nothing reads the topic of a module not in remote_devices; once added, it is online."""
    device = EdgeInput4Device(id="ein4_hall", name="Hall", serial=0xA83C6B64)
    manager = MagicMock()
    manager.config_helper.topic_prefix = "boneio"
    manager.remote_devices.get_all_devices.return_value = {}
    mgr = CANopenManager(manager=manager, config={"enabled": True, "node_id": 1, "mode": "master"})
    mgr._on_heartbeat(3, "OPERATIONAL")
    node = mgr.nodes[3]
    node.serial, node.heartbeat_ms, node.input_states = "a83c6b64", 1000, [0, 0, 0, 0]
    mgr._set_kind(node, NodeKind.EDGE_INPUT4)
    send = manager.message_bus.send_message
    assert published(send) == []

    manager.remote_devices.get_all_devices.return_value = {"ein4_hall": device}
    mgr.attach_configured_modules()
    assert published(send) == [(TOPIC, "online")]
