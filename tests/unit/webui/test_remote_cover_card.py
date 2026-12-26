"""What the panel's card of a cover on another device shows and sends, for each way the device is connected.

The requests are the card's own, through the routes; the devices are the real
ones up to what they would put on the wire. A controller over its native API
is in ``test_remote_output_boneio_api``.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI

from boneio.components.cover.remote import RemoteCoverOutput
from boneio.core.manager.manager import Manager
from boneio.core.manager.remote import RemoteDeviceManager
from boneio.core.remote import esphome
from boneio.core.remote.base import RemoteDeviceType
from boneio.core.remote.can import BlackDevice, CANRemoteDevice
from boneio.core.remote.esphome import ESPHomeRemoteDevice
from boneio.core.remote.mqtt import MQTTRemoteDevice
from boneio.core.remote.zigbee2mqtt import Zigbee2MQTTDevice
from boneio.hardware.can.client import COVER_COMMANDS
from boneio.hardware.can.description import DescribedCover, SlaveDescription
from boneio.webui.routes import covers as covers_route
from boneio.webui.routes import remote_devices as devices_route

IEEE = "0x00158d0001a2b3cb"
#: What the card sends, in this order: its buttons, then its sliders.
CARD = [("action", {"action": "open"}), ("action", {"action": "stop"}), ("action", {"action": "close"}),
        ("set_position", {"position": 35}), ("set_tilt", {"tilt": 0}), ("set_tilt", {"tilt": 100}),
        ("set_tilt", {"tilt": 60})]


async def post(manager: Manager, path: str, body: dict) -> int:
    """The status of a POST to the panel's routes."""
    app = FastAPI()
    for route in (covers_route, devices_route):
        app.include_router(route.router)
        app.dependency_overrides[route.get_manager] = lambda: manager
    said = []

    async def receive():
        return {"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}

    async def send(message):
        said.append(message)

    await app({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "path": path,
               "raw_path": path.encode(), "root_path": "", "scheme": "http", "query_string": b"",
               "headers": [(b"content-type", b"application/json")], "server": ("x", 80), "client": ("x", 1)},
              receive, send)
    return said[0]["status"]


def house(device, cover_id: str = "blind") -> tuple[Manager, RemoteCoverOutput]:
    """A manager with this device and one remote cover on it, "far"."""
    manager = Manager.__new__(Manager)
    manager._pending_tilt_restores = {}
    manager.remote_devices = RemoteDeviceManager(message_bus=device.bus)
    manager.remote_devices.add_device(device)
    cover = RemoteCoverOutput(id="far", name="Far", device_id=device.id, cover_id=cover_id, remote_source="x",
                              event_bus=MagicMock())
    cover._remote_devices_ref = manager.remote_devices
    cover._resolve_device_manager()
    manager.covers = SimpleNamespace(get_controllable={"far": cover}.get)
    return manager, cover


def events(cover) -> list:
    return [call.args[0].state for call in cover._event_bus.trigger_event.call_args_list]


def mqtt(device_type=RemoteDeviceType.BONEIO_BLACK, **cover):
    device = MQTTRemoteDevice(id="peer", name="Peer", device_type=device_type, covers=[{"id": "blind", **cover}])
    device.bus = MagicMock()
    device.sent = lambda: [(c.kwargs["topic"], c.kwargs["payload"]) for c in device.bus.send_message.call_args_list]
    return device


def esp(**traits):
    device = ESPHomeRemoteDevice(id="esp", name="ESP", host="esp.local")
    device.bus, device._client, device.connect = None, MagicMock(), AsyncMock(return_value=True)
    device._covers_list = [{"id": "blind", "name": "Blind", "key": 7, "device_id": 0, **traits}]
    device._cover_keys["blind"] = 7
    device.sent = lambda: [{k: v for k, v in c.kwargs.items() if k != "device_id"}
                           for c in device._client.cover_command.call_args_list]
    return device


def can_node(tilt=True):
    return SimpleNamespace(node_id=5, name="Slave", serial="00c0ffee", is_online=True, is_operational=True,
                           configured_device=None, covers={}, outputs={},
                           description=SlaveDescription(covers=(DescribedCover(3, "blind", "Blind", None, tilt),)))


def can(node, configured=True):
    canopen = SimpleNamespace(nodes={5: node}, send_cover_command_to_node=AsyncMock(return_value=True))
    if configured:
        device = BlackDevice(id="slave", name="Slave", serial=0x00C0FFEE)
        device.canopen, device.node_id, device.description = canopen, 5, node.description
        device.set_online(True)
    else:
        device = CANRemoteDevice(node=node, canopen_manager=canopen)
    device.bus = None
    device.sent = lambda: [(COVER_COMMANDS[c.args[2]], c.args[3])
                           for c in canopen.send_cover_command_to_node.await_args_list]
    return device


async def zigbee(*features):
    device = Zigbee2MQTTDevice(id="zigbee", name="Zigbee", event_bus=None)
    device.bus = MagicMock(subscribe_and_listen=AsyncMock())
    await device.start(device.bus)
    await device._on_message("zigbee2mqtt/bridge/state", "online")
    number = {"type": "numeric", "access": 7, "value_min": 0, "value_max": 100}
    exposes = [{"type": "cover", "features": [
        {"type": "enum", "name": "state", "property": "state", "access": 3, "values": ["OPEN", "CLOSE", "STOP"]},
        *({**number, "name": name, "property": name} for name in features)]}]
    device.listed = json.dumps([{"ieee_address": IEEE, "friendly_name": "blind", "type": "Router",
                                 "definition": {"model": "m", "vendor": "v", "description": "d", "exposes": exposes}}])
    await device._on_message("zigbee2mqtt/bridge/devices", device.listed)
    device.sent = lambda: [json.loads(c.args[1]) for c in device.bus.send_message.call_args_list
                           if c.args[0].endswith("/set")]
    return device


SENT_CAN = [("OPEN", 0), ("STOP", 0), ("CLOSE", 0), ("SET_POSITION", 35), ("TILT", 0), ("TILT", 100), ("TILT", 60)]


async def make(name: str) -> tuple:
    if name == "mqtt":
        prefix = "boneio/peer/cmd/cover/blind"
        return mqtt(kind="venetian"), "blind", [
            (f"{prefix}/set", "OPEN"), (f"{prefix}/set", "STOP"), (f"{prefix}/set", "CLOSE"), (f"{prefix}/pos", "35"),
            (f"{prefix}/tilt", "0"), (f"{prefix}/tilt", "100"), (f"{prefix}/tilt", "60")]
    if name == "mqtt esphome":
        prefix = "peer/cover/blind"
        return mqtt(RemoteDeviceType.ESPHOME, supports_tilt=True), "blind", [
            (f"{prefix}/command", "OPEN"), (f"{prefix}/command", "STOP"), (f"{prefix}/command", "CLOSE"),
            (f"{prefix}/position/command", "35"), (f"{prefix}/tilt/command", "0"), (f"{prefix}/tilt/command", "100"),
            (f"{prefix}/tilt/command", "60")]
    if name == "esphome":
        return esp(supports_tilt=True), "blind", [
            {"position": 1.0}, {"stop": True}, {"position": 0.0}, {"position": 0.35}, {"tilt": 0.0}, {"tilt": 1.0},
            {"tilt": 0.6}]
    if name == "can":
        return can(can_node()), "blind", SENT_CAN
    if name == "can by node":
        return can(can_node(), configured=False), "blind", SENT_CAN
    return await zigbee("position", "tilt"), f"{IEEE}/state", [
        {"state": "OPEN"}, {"state": "STOP"}, {"state": "CLOSE"}, {"position": 35}, {"tilt": 0}, {"tilt": 100},
        {"tilt": 60}]


PROTOCOLS = ["mqtt", "mqtt esphome", "esphome", "can", "can by node", "zigbee"]


@pytest.fixture(autouse=True)
def _esphome_installed(monkeypatch):
    monkeypatch.setattr(esphome, "ESPHOME_API_AVAILABLE", True)


@pytest.mark.parametrize("name", PROTOCOLS)
async def test_every_control_of_the_card_reaches_the_device(name):
    device, cover_id, sent = await make(name)
    manager, cover = house(device, cover_id)
    assert cover.kind == "venetian"
    assert [await post(manager, f"/api/covers/far/{path}", body) for path, body in CARD] == [200] * len(CARD)
    assert device.sent() == sent


async def test_a_can_cover_without_an_entry_has_the_same_controls():
    """Its tile is drawn from the list of remote devices and sends to the device's own route."""
    device = can(can_node())
    manager, _ = house(device)
    bodies = [{"action": "open"}, {"action": "stop"}, {"action": "close"}, {"action": "set_position", "position": 35},
              *({"action": "tilt", "tilt_position": tilt} for tilt in (0, 100, 60))]
    path = "/api/remote-devices/slave/cover/blind/action"
    assert [await post(manager, path, body) for body in bodies] == [200] * len(bodies)
    assert device.sent() == SENT_CAN
    assert [await post(manager, path, {"action": action}) for action in ("set_position", "tilt")] == [400, 400]


@pytest.mark.parametrize("path, body", [CARD[0], CARD[3], CARD[5]])
async def test_a_command_the_device_did_not_take_is_an_error(path, body):
    device = can(can_node())
    device.set_online(False)
    manager, _ = house(device)
    assert await post(manager, f"/api/covers/far/{path}", body) == 500


# ── slats ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("device", [
    lambda: mqtt(), lambda: mqtt(kind="time"), lambda: esp(supports_tilt=False), lambda: can(can_node(tilt=False)),
    lambda: can(can_node(tilt=False), configured=False)])
async def test_a_cover_without_slats_gets_no_slat_controls(device):
    manager, cover = house(device())
    cover.on_remote_state_change({"position": 0.5, "tilt": 0.0, "current_operation": 0})
    assert cover.kind == "cover" and events(cover)[-1].kind == "cover"
    assert await post(manager, "/api/covers/far/set_tilt", {"tilt": 0}) == 400


async def test_a_zigbee_cover_says_what_it_takes():
    _, cover = house(await zigbee(), f"{IEEE}/state")
    assert (cover.kind, cover.supports_position) == ("cover", False)
    _, cover = house(await zigbee("position", "tilt"), f"{IEEE}/state")
    assert (cover.kind, cover.supports_position) == ("venetian", True)


async def test_an_esphome_cover_says_what_it_takes():
    _, cover = house(esp(supports_tilt=True, supports_position=False))
    cover.on_remote_state_change({"position": 1.0, "current_operation": 0})
    assert events(cover)[-1].supports_position is False
    _, cover = house(mqtt())
    cover.on_remote_state_change({"position": 1.0, "current_operation": 0})
    assert events(cover)[-1].supports_position is None  # not told: the slider stays


async def test_a_peer_described_after_the_start_is_told_to_the_panel():
    device = mqtt()
    device.covers_from_config = False
    manager, cover = house(device)
    assert events(cover)[-1].kind == "cover"
    discovery = [{"id": "blind", "name": "Blind", "kind": "venetian", "supports_tilt": True}]
    manager.remote_devices.handle_discovery_message("boneio/peer/discovery/covers", json.dumps(discovery))
    told = events(cover)
    assert told[-1].kind == "venetian" and told[-1].timestamp == 0
    manager.remote_devices.handle_discovery_message("boneio/peer/discovery/covers", json.dumps(discovery))
    assert len(events(cover)) == len(told)  # nothing new in it


async def test_a_peer_that_sends_a_tilt_has_slats_whatever_the_configuration_says():
    """Neither discovery nor the configuration need say it: only a cover with slats sends one."""
    device = mqtt(kind="time")
    _, cover = house(device)
    await device.follow_covers(MagicMock(subscribe_and_listen=AsyncMock()))
    topic = "boneio/peer/cover/blind/pos"
    await device._on_message(topic, '{"position": 40, "tilt": 0}')
    assert events(cover)[-1].kind == "venetian"
    await device._on_message(topic, '{"position": 40}')
    assert events(cover)[-1].kind == "cover"


async def test_an_esphome_over_mqtt_that_sends_a_tilt_has_slats():
    device = mqtt(RemoteDeviceType.ESPHOME)
    _, cover = house(device)
    await device.follow_covers(MagicMock(subscribe_and_listen=AsyncMock()))
    await device._on_message("peer/cover/blind/position/state", "40")
    assert events(cover)[-1].kind == "cover"
    await device._on_message("peer/cover/blind/tilt/state", "0")
    await device._on_message("peer/cover/blind/position/state", "50")
    assert events(cover)[-1].kind == "venetian"


async def test_a_slave_described_after_the_start_is_told_to_the_panel():
    from boneio.core.manager.canopen import CANopenManager

    node = can_node()
    device = can(node)
    device.description = None
    _, cover = house(device)
    assert events(cover)[-1].kind == "cover"
    manager = CANopenManager.__new__(CANopenManager)
    manager._manager, manager.slave_entities = None, None
    device.description = node.description
    manager._publish_slave(device, node)
    assert events(cover)[-1].kind == "venetian"


# ── a boneIO Black on CAN used by its node number ────────────────────────


async def test_a_cover_of_a_black_known_only_by_its_node_can_be_driven():
    """It does not tell its covers' states here, as it does not its outputs': available, and unknown."""
    _, cover = house(can(can_node(), configured=False))
    assert (cover.available, cover.state) == (True, "unknown")
    assert events(cover)[-1].available is True


async def test_such_a_black_found_after_the_start_gets_its_covers_and_is_there_after_a_reload():
    from boneio.core.manager.canopen import CANopenManager
    from boneio.hardware.can.node import NodeKind

    devices = RemoteDeviceManager()
    cover = RemoteCoverOutput(id="far", name="Far", device_id="can_5", cover_id="blind", remote_source="can",
                              event_bus=MagicMock())
    cover._remote_devices_ref = devices
    canopen = CANopenManager.__new__(CANopenManager)
    canopen._registered_blacks, canopen.slave_entities = set(), None
    canopen._manager = SimpleNamespace(remote_devices=devices, covers=SimpleNamespace(_covers={"far": cover}))
    node = can_node()
    node.kind, node.reported_online = NodeKind.BLACK, True
    canopen._nodes = {5: node}
    canopen._register_black(node)
    assert cover.available is True and cover.kind == "venetian"

    # A save of remote_devices starts from what is configured; this one is not.
    await devices.reload([])
    assert devices.get_device("can_5") is None
    canopen.attach_configured_modules()
    assert devices.get_device("can_5") is not None
