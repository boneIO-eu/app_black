"""``mqtt.publish_own`` off: on the broker for other devices, telling it nothing of this controller.

The real application runs here, from its configuration to its shutdown,
against a broker held in memory: what is left on that broker is the point.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import signal
import sys
import time
from collections import Counter
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

pytest.importorskip("aiomqtt", reason="aiomqtt not installed in test environment")

mock_gpiod = MagicMock()
sys.modules.setdefault("gpiod", mock_gpiod)
sys.modules.setdefault("gpiod.line", mock_gpiod.line)

from aiomqtt import MqttError, Topic  # noqa: E402

from boneio import runner  # noqa: E402
from boneio.components.sensor import virtual_energy  # noqa: E402
from boneio.core.config.config_helper import ConfigHelper  # noqa: E402
from boneio.core.config.yaml_util import load_config_from_file  # noqa: E402
from boneio.core.manager import manager as manager_module  # noqa: E402
from boneio.core.manager.remote import RemoteDeviceManager  # noqa: E402
from boneio.core.messaging import mqtt as mqtt_module  # noqa: E402
from boneio.core.messaging.mqtt import OWN_RETAINED, MQTTClient  # noqa: E402
from boneio.core.native_api.bus import NativeApiBus  # noqa: E402
from boneio.core.state import manager as state_module  # noqa: E402
from boneio.core.state.manager import StateManager  # noqa: E402
from tests.mocks.i2c import MockSMBus2I2C  # noqa: E402

SERIAL = "blk000001"
P = f"boneio/{SERIAL}"
#: The same length plus a digit: a prefix compared without its slash takes it for ours.
LONGER = f"{P}2"
PEER = "boneio/blk00000a"
SOCKET = "0x00124b0022aaaaaa"

CONFIG = f"""
boneio: {{name: black, device_type: 32x10a, version: '1.1', serial_override: {SERIAL}, config_version: 12}}
native_api: {{enabled: true}}
areas: [{{id: salon, name: Salon}}]
output:
  - {{id: lamp, boneio_output: out_01, output_type: light, area: salon, adjustable_duration: true}}
  - {{id: fan, boneio_output: out_02, output_type: switch}}
  - {{id: up, boneio_output: out_03, output_type: cover}}
  - {{id: down, boneio_output: out_04, output_type: cover}}
  - {{id: valve1, boneio_output: out_05, output_type: valve}}
output_group: [{{id: both, outputs: [lamp, fan]}}]
cover: [{{id: blind, open_relay: up, close_relay: down, open_time: 1s, close_time: 1s}}]
event: [{{id: btn, boneio_input: in_01}}]
binary_sensor: [{{id: door, boneio_input: in_02}}]
virtual_switch: [{{id: away, name: Away}}]
virtual_energy_sensor: [{{id: ves, name: Ves, output_id: lamp, sensor_type: power, power_usage: 60W}}]
schedule:
  - {{id: night, name: Night, trigger: {{type: time, at: '23:00'}}, actions: [{{action: output, boneio_output: fan}}]}}
template:
  - {{id: heating, name: Heating, platform: thermostat, sensor_id: t1, output_id: fan}}
  - {{id: alarm, name: Alarm, platform: alarm_control_panel, codes: [{{name: me, code: '1234'}}],
      zones: [{{name: z, inputs: [door], arm_modes: [armed_away]}}]}}
  - {{id: garden, name: Garden, platform: irrigation, zones: [{{id: lawn, name: Lawn, valve_id: valve1, run_duration: 5min}}]}}
remote_devices:
  - {{id: blk00000a, name: Garage, protocol: mqtt}}
  - {{id: z2m, name: Zigbee, protocol: zigbee2mqtt, zigbee2mqtt: {{base_topic: zigbee2mqtt}}}}
remote_inputs:
  - {{id: garage_btn, name: Garage, remote_source: mqtt, device_id: blk00000a, input_id: in_04}}
remote_outputs:
  - {{id: garage_lamp, name: Garage lamp, remote_source: mqtt, device_id: blk00000a, output_id: out_01}}
  - {{id: socket, name: Socket, remote_source: zigbee2mqtt, device_id: z2m, output_id: '{SOCKET}/state'}}
"""

ZIGBEE_DEVICES = [{
    "ieee_address": SOCKET, "friendly_name": "socket", "type": "Router", "supported": True,
    "definition": {"model": "S", "vendor": "V", "description": "", "exposes": [{"type": "switch", "features": [
        {"type": "binary", "property": "state", "name": "state", "access": 7, "value_on": "ON", "value_off": "OFF"},
    ]}]},
}]

#: What other devices keep on the broker, some of it below this controller's own prefix.
OF_OTHERS = {
    f"{PEER}/state": "online",
    f"{PEER}/input/in_04": "released",
    f"{LONGER}/state": "online",
    f"{LONGER}/output/lamp": '{"state": "ON"}',
    f"homeassistant/switch/{SERIAL}2/lamp/config": '{"name": "x"}',
    "homeassistant/switch/shelly/relay/config": '{"name": "x"}',
    f"{P}/discovery/managed_by/blk00000b": '{"name": "Attic", "serial": "blk00000b"}',
    f"{P}/cmd/note": "kept",
    "zigbee2mqtt/bridge/state": '{"state": "online"}',
    "zigbee2mqtt/bridge/devices": json.dumps(ZIGBEE_DEVICES),
}
#: What earlier runs left that no run sends again.
LEFTOVERS = {
    f"{P}/output/sold": '{"state": "ON"}',
    f"{P}/modbus/meter/state": "online",
    f"{P}/modbus/meter/polling": '{"state": "ON"}',
    f"{P}/can/abc/state": "online",
    f"homeassistant/sensor/{SERIAL}/meter_power/config": '{"name": "Power"}',
}


class Broker:
    """Retained messages, subscriptions and everything ever published, in order."""

    def __init__(self, **retained: str) -> None:
        self.retained: dict[str, bytes] = {}
        self.published: list[tuple[str, bytes, bool, int]] = []
        self.clients: list[_Client] = []
        self.wills: list[Any] = []

    def hold(self, messages: dict[str, str]) -> None:
        self.retained.update({topic: payload.encode() for topic, payload in messages.items()})

    def send(self, topic: str, payload: bytes, retain: bool = False) -> None:
        if retain:
            self.retained[topic] = payload
            if not payload:
                del self.retained[topic]
        for client in self.clients:
            if any(Topic(topic).matches(f) for f in client.filters):
                client.inbox.put_nowait(SimpleNamespace(topic=Topic(topic), payload=payload, retain=False))

    def drop(self) -> None:
        for client in list(self.clients):
            client.inbox.put_nowait(None)

    def sent_to(self, topic: str) -> list[bytes]:
        return [payload for t, payload, *_ in self.published if t == topic]

    def own(self) -> dict[str, bytes]:
        """What the broker holds of this controller, commands and what others wrote left out."""
        return {
            t: p for t, p in self.retained.items()
            if t.startswith((f"{P}/", "homeassistant/")) and t not in OF_OTHERS
        }


class _Client:
    """As much of aiomqtt's client as MQTTClient uses."""

    def __init__(self, broker: Broker) -> None:
        self.broker = broker
        self.filters: set[str] = set()
        self.inbox: asyncio.Queue = asyncio.Queue()

    async def __aenter__(self) -> _Client:
        self.broker.clients.append(self)
        return self

    async def __aexit__(self, *_exc: object) -> bool:
        self.broker.clients.remove(self)
        return False

    async def publish(self, topic, payload=None, qos=0, retain=False, timeout=10) -> None:
        await asyncio.sleep(0)
        payload = payload.encode() if isinstance(payload, str) else payload or b""
        self.broker.published.append((topic, payload, retain, qos))
        self.broker.send(topic, payload, retain)

    async def subscribe(self, topics, **_kwargs) -> None:
        for topic_filter, _qos in topics:
            self.filters.add(topic_filter)
            for topic, payload in list(self.broker.retained.items()):
                if Topic(topic).matches(topic_filter):
                    self.inbox.put_nowait(SimpleNamespace(topic=Topic(topic), payload=payload, retain=True))

    async def unsubscribe(self, topics, **_kwargs) -> None:
        self.filters -= set(topics)

    @property
    def messages(self) -> _Client:
        return self

    def __len__(self) -> int:
        return self.inbox.qsize()

    def __aiter__(self) -> _Client:
        return self

    async def __anext__(self):
        if (message := await self.inbox.get()) is None:
            raise MqttError("connection lost")
        return message


@pytest.fixture
def broker(monkeypatch) -> Broker:
    """A broker MQTTClient connects to, and an application that touches nothing of this computer."""
    held = Broker()

    def client(host, port, will, **_options) -> _Client:
        held.wills.append(will)
        return _Client(held)

    monkeypatch.setattr(mqtt_module, "AsyncioClient", client)
    monkeypatch.setattr(mqtt_module, "REPLAY_SECONDS", 0.1)
    monkeypatch.setattr(virtual_energy, "RESTORE_GRACE_SECONDS", 0.2)
    monkeypatch.setattr(state_module, "FLUSH_GATHER_SECONDS", 0.05)
    monkeypatch.setattr(manager_module, "SMBus2I2C", MockSMBus2I2C)
    monkeypatch.setattr("boneio.core.nodered_guard.ensure_admin_auth", AsyncMock())
    monkeypatch.setattr("boneio.core.proxy_switch.run", AsyncMock())
    monkeypatch.setattr("boneio.core.net.mdns.advertise", AsyncMock())
    monkeypatch.setattr("boneio.migrations.runner.MigrationRunner.startup_check", MagicMock())
    monkeypatch.setattr("boneio.hardware.gpio.input.manager.GpioManager.start", AsyncMock())
    monkeypatch.setattr("boneio.core.manager.display.DisplayManager._configure_oled", MagicMock())
    initialize = RemoteDeviceManager.initialize
    monkeypatch.setattr(
        RemoteDeviceManager, "initialize", lambda self, delay_seconds=0, **kw: initialize(self, delay_seconds=0, **kw)
    )
    return held


async def until(condition, seconds: float = 10.0) -> None:
    async with asyncio.timeout(seconds):
        while not condition():
            await asyncio.sleep(0.02)


@contextlib.asynccontextmanager
async def running(broker: Broker, tmp_path, monkeypatch, mqtt: str = ""):
    """The application with ``mqtt`` added to its mqtt section, up; stopped by SIGTERM on leaving."""
    config_file = tmp_path / "config" / "config.yaml"
    config_file.parent.mkdir(exist_ok=True)
    config_file.write_text(f"mqtt: {{host: broker, username: u, password: p{mqtt}}}\n{CONFIG}", encoding="utf-8")
    native: list[tuple[str, Any, bool]] = []
    built: list[Any] = []

    class Recorded(manager_module.Manager):
        def __init__(self, *args, **kwargs) -> None:
            built.append(self)
            super().__init__(*args, **kwargs)

    send = NativeApiBus.send_message
    with monkeypatch.context() as patch:
        patch.setattr(runner, "Manager", Recorded)
        patch.setattr(
            NativeApiBus, "send_message",
            lambda self, topic, payload, retain=False, qos=0:
                native.append((topic, payload, retain)) or send(self, topic, payload, retain, qos),
        )
        app = asyncio.create_task(runner.async_run(load_config_from_file(str(config_file), left_out=[]), str(config_file)))
        try:
            await until(lambda: app.done() or (built and getattr(built[0], "_startup_complete", False)), 20)
            assert not app.done(), app.exception()
            manager = built[0]
            await until(lambda: "garage_btn" in manager.inputs._inputs)
            yield SimpleNamespace(manager=manager, native=native, client=manager.message_bus.mqtt)
        finally:
            os.kill(os.getpid(), signal.SIGTERM)
            await asyncio.wait_for(app, 20)


async def settled(ctl) -> None:
    """What was sent has reached the broker, and what it sent back was handled."""
    for _ in range(3):
        await ctl.client.publish_queue.join()
        await asyncio.sleep(0.05)


async def live(ctl, broker: Broker) -> None:
    """A day in the life: every kind of state change, a command from the broker, a reload of each section."""
    manager = ctl.manager
    for command in (f"{P}/cmd/output/lamp/set", f"{P}/cmd/group/both/set", f"{P}/cmd/virtual_switch/away/set"):
        broker.send(command, b"ON")
    broker.send(f"{P}/cmd/cover/blind/set", b"OPEN")
    broker.send(f"{P}/cmd/output/lamp/set_duration", b"60")
    broker.send(f"{P}/cmd/climate/heating/temperature/set", b"23")
    broker.send(f"{P}/cmd/alarm/alarm/set", b'{"action": "ARM_AWAY", "code": "1234"}')
    broker.send(f"{P}/cmd/schedule/night/set", b"OFF")
    broker.send("homeassistant/status", b"online")
    await until(lambda: manager.outputs.get_output("lamp").state == "ON")
    manager.inputs._inputs["door"].press_callback("pressed", None)
    manager.inputs._inputs["btn"].press_callback("single", None)
    await asyncio.sleep(0.1)
    manager._config_helper._config_cache = None
    result = await manager.reload_config([
        "output", "output_group", "cover", "event", "binary_sensor", "virtual_switch", "virtual_energy_sensor",
        "schedule", "template", "sensor", "remote_devices", "remote_outputs", "remote_inputs", "modbus_devices",
    ])
    assert not result["failed_sections"], result
    await asyncio.sleep(0.6)  # an output says its state half a second after it is built
    broker.send(f"{P}/cmd/output/lamp/set", b"OFF")
    await until(lambda: manager.outputs.get_output("lamp").state == "OFF")
    await manager.republish_all_entity_states()
    await settled(ctl)


async def reconnected(ctl, broker: Broker) -> None:
    before = broker.clients[0]
    broker.drop()
    await until(lambda: broker.clients and broker.clients[0] is not before)
    await settled(ctl)


@pytest.mark.parametrize("others", ["", ", ha_discovery: {enabled: false}, send_boneio_autodiscovery: false"])
async def test_nothing_of_the_controller_is_left_on_the_broker(broker, tmp_path, monkeypatch, others):
    broker.hold(OF_OTHERS)
    async with running(broker, tmp_path, monkeypatch) as ctl:
        await live(ctl, broker)
    before = broker.own()
    assert len(before) > 40 and f"{P}/energy/ves" in before  # a full tree, as a published controller leaves it
    kinds = {t.removeprefix(f"{P}/") for t in before if t.startswith(f"{P}/")}
    listed = [Topic(t) for t in kinds if not t.startswith("energy/")]
    assert [str(t) for t in listed if not any(t.matches(f) for f in OWN_RETAINED)] == []
    broker.hold(LEFTOVERS)
    broker.published.clear()
    broker.wills.clear()

    async with running(broker, tmp_path, monkeypatch, f", publish_own: false{others}") as ctl:
        await until(lambda: ctl.client._own_retained_cleared)
        await until(lambda: not broker.own())
        cleared = Counter(topic for topic, *_ in broker.published)
        assert max(cleared[t] for t in before) == 1
        await live(ctl, broker)
        await reconnected(ctl, broker)
        await live(ctl, broker)
    assert broker.own() == {}
    assert {t: p.decode() for t, p in broker.retained.items() if t in OF_OTHERS} == OF_OTHERS
    ours = [m for m in broker.published if m[0].startswith((f"{P}/", "homeassistant/")) and m[1]]
    assert ours == []
    assert [m for m in broker.published if m[0] in OF_OTHERS] == []
    # Once per topic for the whole run, the reconnect and reloads included.
    assert max(Counter(m[0] for m in broker.published if m[0].startswith((f"{P}/", "homeassistant/"))).values()) == 1
    assert set(broker.wills) == {None}
    assert broker.sent_to(f"{PEER}/discovery/managed_by/{SERIAL}")  # what is another device's still goes out


async def test_the_alarm_of_a_sensor_taken_out_leaves_the_broker_and_home_assistant(broker, tmp_path, monkeypatch):
    left = [f"homeassistant/binary_sensor/{SERIAL}/{alarm}_alert/config" for alarm in ("supply", "overheat")]
    left += [f"{P}/{alarm}/{what}" for alarm in ("supply", "overheat") for what in ("state", "attributes")]
    broker.hold(dict.fromkeys(left, '{"state": "ON"}'))
    async with running(broker, tmp_path, monkeypatch):
        await until(lambda: not set(left) & set(broker.retained))


async def test_home_assistant_drops_an_entity_before_its_state_empties(broker, tmp_path, monkeypatch):
    async with running(broker, tmp_path, monkeypatch) as ctl:
        await settled(ctl)
    entities = [t for t in broker.own() if t.startswith("homeassistant/")]
    states = [t for t in broker.own() if t.startswith(f"{P}/")]
    broker.published.clear()
    async with running(broker, tmp_path, monkeypatch, ", publish_own: false") as ctl:
        await until(lambda: ctl.client._own_retained_cleared)
    order = [topic for topic, *_ in broker.published]
    assert max(order.index(t) for t in entities) < min(order.index(t) for t in states)


async def test_the_native_api_gets_the_same_stream_either_way(broker, tmp_path, monkeypatch):
    streams = []
    for extra in ("", ", publish_own: false"):
        home = tmp_path / str(len(streams))  # a state file of its own: neither run starts from the other's
        home.mkdir()
        async with running(broker, home, monkeypatch, extra) as ctl:
            await live(ctl, broker)
            await settled(ctl)
        # What this computer measures differs from one run to the next; the rest is compared whole.
        streams.append(Counter(
            (topic, retain, str(payload)) for topic, payload, retain in ctl.native
            if not topic.startswith((f"{P}/sensor/", f"{P}/energy/", f"{P}/cover/"))
        ))
        # An energy total is measured too, and it is sent more often with publishing off: this API is then
        # its only way out. What is the same is what it says, and that it never falls.
        energy = [(retain, payload) for topic, payload, retain in ctl.native if topic == f"{P}/energy/ves"]
        assert energy and {(retain, *payload) for retain, payload in energy} == {(True, "power", "energy")}
        totals = [payload["energy"] for _, payload in energy]
        assert totals == sorted(totals)
    assert len(streams[0]) > 60
    assert streams[0] == streams[1]


async def test_other_devices_are_heard_and_commanded(broker, tmp_path, monkeypatch, caplog):
    broker.hold(OF_OTHERS)
    async with running(broker, tmp_path, monkeypatch, ", publish_own: false") as ctl:
        manager = ctl.manager
        await until(lambda: manager.remote_devices.get_device("z2m").to_dict())
        broker.send(f"{PEER}/input/in_04", b"pressed", retain=True)
        await until(lambda: manager.inputs._inputs["garage_btn"].last_state == "pressed")

        await manager.outputs.get_output("garage_lamp").async_turn_on()
        await manager.outputs.get_output("socket").async_turn_on()
        await manager._execute_single_action(
            {"action": "mqtt", "action_topic": "shellies/plug/relay/0/command", "action_mqtt_msg": "on"})
        await manager._execute_single_action(
            {"action": "mqtt", "action_topic": f"{P}/cmd/output/fan/set", "action_mqtt_msg": "ON"})
        with caplog.at_level(logging.WARNING, logger="boneio.core.messaging.mqtt"):
            caplog.clear()
            for _ in range(2):
                await manager._execute_single_action(
                    {"action": "mqtt", "action_topic": f"{P}/my/flag", "action_mqtt_msg": "1"})
        await settled(ctl)
        await until(lambda: manager.outputs.get_output("fan").state == "ON")  # there and back through the broker

    assert broker.sent_to(f"{PEER}/cmd/output/out_01/set") == [b"ON"]
    assert [json.loads(p) for p in broker.sent_to("zigbee2mqtt/socket/set")] == [{"state": "ON"}]
    assert broker.sent_to("shellies/plug/relay/0/command") == [b"on"]
    assert broker.sent_to(f"{P}/my/flag") == []
    assert [f"{P}/my/flag" in r.message and "publish_own" in r.message for r in caplog.records] == [True]


async def test_an_energy_total_the_broker_alone_has_is_read_before_it_is_cleared(broker, tmp_path, monkeypatch):
    broker.hold({f"{P}/energy/ves": '{"power": 0, "energy": 16429.0}'})
    async with running(broker, tmp_path, monkeypatch, ", publish_own: false") as ctl:
        await until(lambda: f"{P}/energy/ves" not in broker.retained)
        [sensor] = ctl.manager.sensors.get_virtual_energy_sensors()
        assert sensor.get_total_energy() == 16429.0
    async with running(broker, tmp_path, monkeypatch, ", publish_own: false") as ctl:
        [sensor] = ctl.manager.sensors.get_virtual_energy_sensors()
        assert sensor.get_total_energy() == 16429.0


MANY = [f"m{n:02}" for n in range(20)]


@pytest.mark.parametrize("extra", ["", ", publish_own: false"])
async def test_a_slow_disk_costs_no_total(broker, tmp_path, monkeypatch, extra):
    """The first start after the update: every total is on the broker alone, and a write takes longer than the grace."""
    broker.hold({f"{P}/energy/{ves}": '{"power": 0, "energy": 1000.0}' for ves in MANY})
    monkeypatch.setitem(globals(), "CONFIG", CONFIG.replace(
        "virtual_energy_sensor: [", "virtual_energy_sensor: [" + ", ".join(
            f"{{id: {ves}, name: {ves}, output_id: lamp, sensor_type: power, power_usage: 60W}}" for ves in MANY
        ) + ", "))
    replace = StateManager._replace_file
    writes = []

    def slow(self, payload):
        writes.append(payload)
        time.sleep(0.3)  # the grace is 0.2 s here
        return replace(self, payload)

    monkeypatch.setattr(StateManager, "_replace_file", slow)
    async with running(broker, tmp_path, monkeypatch, extra) as ctl:
        sensors = {s.id: s for s in ctl.manager.sensors.get_virtual_energy_sensors()}
        broker.send(f"{P}/cmd/output/lamp/set", b"ON")
        await until(lambda: sensors["m00"]._last_on is not None)
        broker.send(f"{P}/cmd/output/lamp/set", b"OFF")
        await until(lambda: sensors["m00"]._last_on is None)
        await settled(ctl)
        assert [ves for ves in MANY if sensors[ves].get_total_energy() < 1000.0] == []
        # The broker is let go of them once they are on disk, by a write or two for all.
        if extra:
            await until(lambda: not any(f"{P}/energy/{ves}" in broker.retained for ves in MANY))
    assert len(writes) < 10
    sent = [json.loads(p)["energy"] for t, p, *_ in broker.published if t.startswith(f"{P}/energy/m") and p]
    assert (min(sent) >= 1000.0) if not extra else sent == []


async def test_a_total_still_queued_when_the_grace_ends_is_waited_for(broker, tmp_path, monkeypatch):
    """The event loop was busy for longer than the grace, with the broker's answer unread."""
    broker.hold({f"{P}/energy/ves": '{"power": 0, "energy": 1000.0}'})
    held = asyncio.Event()
    take = _Client.__anext__

    async def later(self):
        await held.wait()
        return await take(self)

    monkeypatch.setattr(_Client, "__anext__", later)
    async with running(broker, tmp_path, monkeypatch) as ctl:
        [sensor] = ctl.manager.sensors.get_virtual_energy_sensors()
        await ctl.manager.outputs.get_output("lamp").async_turn_on()
        await asyncio.sleep(0.5)  # the grace is 0.2 s
        assert broker.sent_to(f"{P}/energy/ves") == []
        held.set()
        await until(lambda: broker.sent_to(f"{P}/energy/ves"))
        await ctl.manager.outputs.get_output("lamp").async_turn_off()
    assert min(json.loads(p)["energy"] for p in broker.sent_to(f"{P}/energy/ves")) >= 1000.0


async def test_an_energy_total_that_cannot_be_stored_stays_on_the_broker(broker, tmp_path, monkeypatch):
    """A full disk on the first start with publishing off: the broker's copy is the only one that lasts."""
    total = '{"power": 0, "energy": 16429.0}'
    broker.hold({f"{P}/energy/ves": total})
    monkeypatch.setattr(StateManager, "_replace_file", lambda self, payload: False)
    async with running(broker, tmp_path, monkeypatch, ", publish_own: false") as ctl:
        [sensor] = ctl.manager.sensors.get_virtual_energy_sensors()
        await until(lambda: sensor.get_total_energy() == 16429.0)
        broker.send(f"{P}/cmd/output/lamp/set", b"ON")
        await until(lambda: sensor._last_on is not None)
        broker.send(f"{P}/cmd/output/lamp/set", b"OFF")
        await until(lambda: sensor._last_on is None)
        await until(lambda: ctl.client._own_retained_cleared)
        await settled(ctl)
        assert sensor.get_total_energy() >= 16429.0  # counted on, in memory
    assert broker.retained[f"{P}/energy/ves"] == total.encode()
    assert broker.sent_to(f"{P}/energy/ves") == []
