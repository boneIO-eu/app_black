"""A slave Black without a network: its outputs in Home Assistant through the master.

The master as runner.py builds it (real Manager and remote devices), the
slave a CANopenManager with outputs, both on a python-can virtual bus.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from boneio.core.manager.can_slave_ha import entity_key
from boneio.core.messaging.dispatch import PRIVATE_META_KEY
from boneio.hardware.can.node import NodeKind
from tests.unit.core.manager.test_can_slave_description import EXPECTED, SLAVE_SERIAL, make_slave
from tests.unit.core.test_startup_can_module import _master, channel, wait_for  # noqa: F401

DEVICE = {"id": "salon", "name": "Salon Black", "protocol": "can", "device_type": "boneio_black",
          "can": {"serial": SLAVE_SERIAL}}


class StateFile:
    def __init__(self, stored=None):
        self.stored = stored or {}

    def get(self, attr_type, attr, default_value=None):
        return self.stored.get(attr_type, {}).get(attr, default_value)

    def save_attribute(self, attr_type, attribute, value):
        self.stored.setdefault(attr_type, {})[attribute] = value


def master(monkeypatch, channel, state=None, inputs=()):
    manager, _ = _master(monkeypatch, channel, [DEVICE], list(inputs))
    helper = manager.config_helper
    helper.ha_discovery = True
    helper.native_api_enabled = False
    helper.ha_discovery_prefix = "homeassistant"
    helper.serial_number = "master1"
    helper.cmd_topic_prefix = "boneio/test/cmd/"
    manager._state_manager = state or StateFile()
    return manager


def sent(manager) -> dict[str, object]:
    """Last payload per topic the master published."""
    return {c.kwargs["topic"]: c.kwargs["payload"] for c in manager.message_bus.send_message.call_args_list}


def discovery(manager, ha_type: str, output_id: str) -> str:
    return f"homeassistant/{ha_type}/master1/{entity_key('salon', output_id)}/config"


async def started(manager, slave) -> None:
    assert await slave.start()
    await manager.start_canopen()
    await wait_for(lambda: 11 in manager.canopen.nodes and manager.canopen.nodes[11].kind is NodeKind.BLACK)
    await manager.remote_devices.initialize(delay_seconds=0.0)
    await manager.register_remote_inputs()


async def test_a_slaves_outputs_are_entities_on_the_master_and_work_both_ways(monkeypatch, channel):
    manager, slave = master(monkeypatch, channel), make_slave(channel)
    outputs = slave._manager.outputs.get_all_outputs.return_value
    for out in outputs.values():
        out.async_turn_on, out.async_turn_off, out.async_toggle = AsyncMock(), AsyncMock(), AsyncMock()
    try:
        await started(manager, slave)
        msgs = sent(manager)

        light = msgs[discovery(manager, "light", "hall")]
        assert light["name"] == "Światło hol"
        assert light["command_topic"] == "boneio/test/cmd/can_output/can_salon_hall/set"
        assert light["state_topic"] == "boneio/test/can_output/can_salon_hall"
        assert light["device"]["identifiers"] == [f"boneio/test_can_{SLAVE_SERIAL}"]
        assert light["device"]["name"] == "Salon Black"
        assert {"topic": f"boneio/test/can/{SLAVE_SERIAL}/state"} in light["availability"]
        assert light[PRIVATE_META_KEY] == {"source": "can", "id": "hall", "area": None, "parent": "salon"}
        assert msgs[discovery(manager, "switch", "pump")]["name"] == "Pompa"
        # Listed once, by the device it is configured as, not again as can_11.
        assert manager.remote_devices.get_all_available_devices()["can_11"].outputs == []
        # Its cover relays are not outputs of their own: the cover is.
        assert not [t for t in msgs if "blind_up" in t or "blind_down" in t]
        # States the master read from the slave, there from the start.
        assert json.loads(msgs["boneio/test/can_output/can_salon_pump"]) == {"state": "ON"}
        assert json.loads(msgs["boneio/test/can_output/can_salon_hall"]) == {"state": "OFF"}

        # Home Assistant switches the light: the slave's own output.
        await manager.receive_message("boneio/test/cmd/can_output/can_salon_hall/set", "ON")
        await wait_for(lambda: outputs["hall"].async_turn_on.await_count == 1)

        # An action on the master, by the slave's output id.
        assert await manager.remote_devices.control_output(device_id="salon", output_id="pump", action="TOGGLE")
        await wait_for(lambda: outputs["pump"].async_toggle.await_count == 1)

        # The slave reports the change: the entity follows.
        await slave.send_output_state(0, 1)
        await wait_for(lambda: sent(manager).get("boneio/test/can_output/can_salon_hall") == '{"state": "ON"}')

        # Taken out of the configuration: can_11 lists its outputs again.
        manager.remote_devices.get_all_devices = lambda: {}
        manager.canopen.attach_configured_modules()
        assert [o["id"] for o in manager.remote_devices.get_all_available_devices()["can_11"].outputs] == [
            "hall", "pump"]
        manager.remote_devices.get_all_devices = lambda: manager.remote_devices._devices
        manager.canopen.attach_configured_modules()

        # A broker that lost its retained messages gets the states again.
        manager.message_bus.send_message.reset_mock()
        await manager._resend_all_states()
        assert sent(manager)["boneio/test/can_output/can_salon_hall"] == '{"state": "ON"}'

        # An output removed on the slave goes from Home Assistant.
        del outputs["pump"]
        slave._update_description()
        await wait_for(lambda: discovery(manager, "switch", "pump") in sent(manager)
                       and sent(manager)[discovery(manager, "switch", "pump")] is None)
    finally:
        await slave.stop()
        if manager.canopen is not None:
            await manager.canopen.stop()


async def test_a_slave_off_at_start_keeps_its_entities(monkeypatch, channel):
    """Removed by the discovery cleanup and published again later, an entity loses its settings in HA."""
    manager = master(monkeypatch, channel, StateFile({"can_description": {SLAVE_SERIAL: EXPECTED.to_dict()}}))
    try:
        await manager.start_canopen()
        await manager.remote_devices.initialize(delay_seconds=0.0)
        await manager.register_remote_inputs()
        assert sent(manager)[discovery(manager, "light", "hall")]["name"] == "Światło hol"
        manager.config_helper.add_autodiscovery_msg.assert_any_call(
            topic=discovery(manager, "light", "hall"), ha_type="light", payload=sent(manager)[discovery(manager, "light", "hall")]
        )
        # Nothing to switch while it is away.
        assert not await manager.remote_devices.control_output(device_id="salon", output_id="hall", action="ON")
    finally:
        if manager.canopen is not None:
            await manager.canopen.stop()


async def test_a_slave_with_its_own_network_gets_no_entities_here(monkeypatch, channel):
    manager, slave = master(monkeypatch, channel), make_slave(channel)
    slave._config["own_network"] = True
    try:
        await started(manager, slave)
        assert manager.canopen.nodes[11].description.own_network
        assert not [t for t in sent(manager) if t.startswith("homeassistant/")]
        # Actions still reach its outputs.
        device = manager.remote_devices.get_device("salon")
        assert [o["id"] for o in device.outputs] == ["hall", "pump"]
    finally:
        await slave.stop()
        if manager.canopen is not None:
            await manager.canopen.stop()


@pytest.mark.parametrize(("ha_discovery", "native_api", "announced"), [(False, True, True), (False, False, False)])
async def test_slave_entities_are_built_for_the_native_api_alone(monkeypatch, channel, ha_discovery, native_api, announced):
    manager, slave = master(monkeypatch, channel), make_slave(channel)
    manager.config_helper.ha_discovery = ha_discovery
    manager.config_helper.native_api_enabled = native_api
    try:
        await started(manager, slave)
        assert (discovery(manager, "light", "hall") in sent(manager)) is announced
    finally:
        await slave.stop()
        if manager.canopen is not None:
            await manager.canopen.stop()


@pytest.mark.parametrize("ids", [("salon", "hall light"), ("sa.lon", "hall/1")])
def test_an_entity_key_is_a_valid_discovery_id(ids):
    assert all(c.isalnum() or c in "_-" for c in entity_key(*ids))


async def test_a_slaves_cover_moves_from_ha_and_actions_and_reports_back(monkeypatch, channel):
    manager, slave = master(monkeypatch, channel), make_slave(channel)
    blind = slave._manager.covers.get_all_covers.return_value["salon_blind"]
    blind.open, blind.set_cover_position = AsyncMock(), AsyncMock()
    try:
        await started(manager, slave)
        msgs = sent(manager)
        key = entity_key("salon", "salon_blind")
        cover = msgs[f"homeassistant/cover/master1/{key}/config"]
        assert cover["name"] == "Roleta salon" and cover["device_class"] == "shutter"
        assert cover["command_topic"] == f"boneio/test/cmd/can_cover/{key}/set"
        assert cover["set_position_topic"] == f"boneio/test/cmd/can_cover/{key}/pos"
        assert cover["state_topic"] == f"boneio/test/can_cover/{key}/state"
        # Nothing the master's own covers listen on.
        assert not [v for v in cover.values() if isinstance(v, str) and "/cover/" in v]
        # Where it stood when the master started, read from the slave.
        assert msgs[f"boneio/test/can_cover/{key}/state"] == "open"
        assert json.loads(msgs[f"boneio/test/can_cover/{key}/pos"]) == {"position": 40}

        await manager.receive_message(f"boneio/test/cmd/can_cover/{key}/pos", "70")
        await wait_for(lambda: blind.set_cover_position.await_count == 1)
        blind.set_cover_position.assert_awaited_with(position=70)
        assert await manager.remote_devices.control_cover(device_id="salon", cover_id="salon_blind", action="OPEN")
        await wait_for(lambda: blind.open.await_count == 1)

        blind.current_operation, blind.position = "opening", 55
        slave._on_cover_event(SimpleNamespace(entity_id="salon_blind"))
        await wait_for(lambda: sent(manager).get(f"boneio/test/can_cover/{key}/state") == "opening")
        assert json.loads(sent(manager)[f"boneio/test/can_cover/{key}/pos"]) == {"position": 55}
    finally:
        await slave.stop()
        if manager.canopen is not None:
            await manager.canopen.stop()


async def test_a_slat_step_from_ha_reaches_a_slaves_cover_with_its_size(monkeypatch, channel):
    manager, slave = master(monkeypatch, channel), make_slave(channel)
    blind = slave._manager.covers.get_all_covers.return_value["salon_blind"]
    blind.tilt_step_open, blind.tilt_step_close = AsyncMock(), AsyncMock()
    topic = f"boneio/test/cmd/can_cover/{entity_key('salon', 'salon_blind')}/set"
    try:
        await started(manager, slave)
        for message, method, step in (("TILT_STEP_OPEN 25", blind.tilt_step_open, 25),
                                      ("TILT_STEP_CLOSE 25", blind.tilt_step_close, 25),
                                      ("TILT_STEP_OPEN", blind.tilt_step_open, 10),
                                      ("TILT_STEP_CLOSE 500", blind.tilt_step_close, 100)):
            method.reset_mock()
            await manager.receive_message(topic, message)
            await wait_for(lambda method=method: method.await_count == 1)
            method.assert_awaited_once_with(tilt_step=step)
        # A number that cannot be read moves nothing, as for a cover of this controller.
        blind.tilt_step_open.reset_mock()
        await manager.receive_message(topic, "TILT_STEP_OPEN 2.5")
        await asyncio.sleep(0.2)
        blind.tilt_step_open.assert_not_awaited()
    finally:
        await manager.canopen.stop()
        await slave.stop()


async def test_a_slave_runs_no_cover_command_from_another_sender(monkeypatch, channel):
    slave = make_slave(channel)
    blind = slave._manager.covers.get_all_covers.return_value["salon_blind"]
    blind.open = AsyncMock()
    slave._on_pdo(0x300 + 11, bytes([4, 1, 0, 9, 0, 0, 0, 0]))  # from node 9, its master is 1
    slave._on_pdo(0x300 + 11, bytes([4, 1, 0, 1, 0, 0, 0, 0]))
    await wait_for(lambda: blind.open.await_count == 1)
    await asyncio.sleep(0.05)
    assert blind.open.await_count == 1


async def test_a_slaves_inputs_are_on_the_slaves_device(monkeypatch, channel):
    """Its outputs are on the slave's device in Home Assistant; its inputs belong there too."""
    door = {"id": "salon_door", "name": "Drzwi", "remote_source": "can", "device_id": "salon",
            "input_id": "7", "mode": "binary_sensor", "show_in_ha": True}
    manager, slave = master(monkeypatch, channel, inputs=[door]), make_slave(channel)
    try:
        await started(manager, slave)
        msgs = sent(manager)
        sensor = msgs["homeassistant/binary_sensor/master1/salon_door/config"]
        light = msgs[discovery(manager, "light", "hall")]
        assert sensor["device"]["identifiers"] == light["device"]["identifiers"]
        assert sensor["name"] == "Drzwi"
        assert {"topic": f"boneio/test/can/{SLAVE_SERIAL}/state"} in sensor["availability"]
        assert sensor[PRIVATE_META_KEY] == {"source": "can", "id": "salon_door", "area": None, "parent": "salon"}
    finally:
        await slave.stop()
        if manager.canopen is not None:
            await manager.canopen.stop()


def add_strip(slave, state="OFF", brightness=0):
    """A LED on OUT_02 of the slave (CAN number 1)."""
    strip = SimpleNamespace(id="strip", name="Taśma", boneio_output="out_02", output_type="led", state=state,
                            brightness=brightness, check_interlock=lambda: True, async_send_state=AsyncMock(),
                            async_turn_off=AsyncMock())
    strip.set_brightness = lambda value: setattr(strip, "brightness", value)
    slave._manager.outputs.get_all_outputs.return_value["strip"] = strip
    return strip


async def test_a_slaves_led_dims_from_ha_and_reports_its_brightness(monkeypatch, channel):
    """Home Assistant's scale is the local LED's (0-65535); CAN carries 0-255."""
    manager, slave = master(monkeypatch, channel), make_slave(channel)
    strip = add_strip(slave)
    key = entity_key("salon", "strip")
    try:
        await started(manager, slave)
        light = sent(manager)[discovery(manager, "light", "strip")]
        assert light["brightness_command_topic"] == f"boneio/test/cmd/can_output/{key}/set_brightness"
        assert light["brightness_state_topic"] == f"boneio/test/can_output/{key}"
        assert light["brightness_scale"] == 65535

        await manager.receive_message(f"boneio/test/cmd/can_output/{key}/set_brightness", "32896")
        await wait_for(lambda: strip.async_send_state.await_count == 1)
        assert strip.brightness == 128 * 257
        # The bottom of HA's scale is dim, not off.
        await manager.receive_message(f"boneio/test/cmd/can_output/{key}/set_brightness", "100")
        await wait_for(lambda: strip.async_send_state.await_count == 2)
        assert strip.brightness == 257

        strip.state = "ON"
        slave._on_output_event(SimpleNamespace(entity_id="strip", state=SimpleNamespace(state="ON")))
        await wait_for(lambda: sent(manager).get(f"boneio/test/can_output/{key}")
                       == json.dumps({"state": "ON", "brightness": 257}))
    finally:
        await slave.stop()
        if manager.canopen is not None:
            await manager.canopen.stop()


async def test_the_masters_brightness_actions_dim_a_slaves_led(monkeypatch, channel):
    manager, slave = master(monkeypatch, channel), make_slave(channel)
    strip = add_strip(slave)

    async def act(action, **kwargs):
        assert await manager.remote_devices.control_output(device_id="salon", output_id="strip", action=action,
                                                           **kwargs)

    try:
        await started(manager, slave)
        await act("SET_BRIGHTNESS", brightness=100)
        await wait_for(lambda: strip.brightness == 100 * 257)
        await act("BRIGHTNESS_UP", brightness_step=10)  # from what was just set, before the slave answers
        await wait_for(lambda: strip.brightness == 126 * 257)
        await act("ON", brightness=20)
        await wait_for(lambda: strip.brightness == 20 * 257)
        await act("BRIGHTNESS_DOWN")  # at the bottom: off
        await wait_for(lambda: strip.async_turn_off.await_count == 1)
    finally:
        await slave.stop()
        if manager.canopen is not None:
            await manager.canopen.stop()


async def test_a_master_started_after_the_slave_knows_its_leds_brightness(monkeypatch, channel):
    """TPDO1 carries a brightness only on a change; the master reads it (0x2114) when it recognises the slave."""
    manager, slave = master(monkeypatch, channel), make_slave(channel)
    add_strip(slave, state="ON", brightness=200 * 257)
    try:
        await started(manager, slave)
        await wait_for(lambda: sent(manager).get(f"boneio/test/can_output/{entity_key('salon', 'strip')}")
                       == json.dumps({"state": "ON", "brightness": 200 * 257}))
    finally:
        await slave.stop()
        if manager.canopen is not None:
            await manager.canopen.stop()


async def test_a_remote_cover_on_the_slave_follows_it(monkeypatch, channel):
    from unittest.mock import MagicMock

    from boneio.components.cover.remote import RemoteCoverOutput
    from boneio.core.events import EventBus

    manager, slave = master(monkeypatch, channel), make_slave(channel)
    blind = slave._manager.covers.get_all_covers.return_value["salon_blind"]
    try:
        await started(manager, slave)
        remote = RemoteCoverOutput(
            id="r", name="r", device_id="salon", cover_id="salon_blind", remote_source="can",
            event_bus=EventBus(loop=MagicMock()), message_bus=MagicMock(), topic_prefix="boneio",
        )
        remote._device_manager = manager.remote_devices.get_device("salon")
        remote._register_state_callback()
        # Where it stood when the master started, and on the bus.
        assert remote.available and remote.position == 40 and remote.supports_tilt is False

        blind.current_operation, blind.position = "opening", 55
        slave._on_cover_event(SimpleNamespace(entity_id="salon_blind"))
        await wait_for(lambda: remote.position == 55)
        assert remote.current_operation == "opening"

        manager.remote_devices.get_device("salon").set_online(False)
        assert remote.available is False

        # Removed: it hears nothing more from the slave.
        manager.remote_devices.get_device("salon").unregister_cover_callback("salon_blind")
        manager.remote_devices.get_device("salon").set_online(True)
        blind.current_operation, blind.position = "closing", 10
        slave._on_cover_event(SimpleNamespace(entity_id="salon_blind"))
        await asyncio.sleep(0.2)
        assert remote.available is False and remote.position == 55
    finally:
        await slave.stop()
        if manager.canopen is not None:
            await manager.canopen.stop()


def large_black():
    from boneio.hardware.can.description import DescribedOutput, SlaveDescription

    description = SlaveDescription(outputs=tuple(
        DescribedOutput(i, f"out{i}", f"Output {i}", "switch") for i in range(25)
    ))
    return SimpleNamespace(id="salon", name="Salon", serial=int(SLAVE_SERIAL, 16), description=description,
                           covers_described=lambda: None)


async def test_large_black_announces_between_turns_and_reads_latest_states(monkeypatch, channel):
    manager = master(monkeypatch, channel)
    device = large_black()
    node = SimpleNamespace(outputs={0: 0}, covers={}, fw_version="1.7")
    entities = manager.canopen.slave_entities
    manager.canopen._publish_slave(device, node)
    assert len(entities.keys) == 25
    assert manager.config_helper.reserve_autodiscovery_msg.call_count == 25
    await asyncio.sleep(0)
    assert discovery(manager, "switch", "out0") in sent(manager)
    assert discovery(manager, "switch", "out24") not in sent(manager)
    node.outputs[0] = 1
    entities.output_state("salon", "out24", True)
    assert json.loads(sent(manager)["boneio/test/can_output/can_salon_out24"]) == {"state": "ON"}
    await wait_for(lambda: "boneio/test/can_output/can_salon_out0" in sent(manager))
    assert json.loads(sent(manager)["boneio/test/can_output/can_salon_out0"]) == {"state": "ON"}
    for i in range(25):
        assert sent(manager)[discovery(manager, "switch", f"out{i}")]["device"]["sw_version"] == "1.7"


@pytest.mark.parametrize("reason", ["reload", "forget", "stop"])
async def test_pending_discovery_never_reappears_after_change(monkeypatch, channel, reason):
    from boneio.hardware.can.description import DescribedOutput, SlaveDescription

    manager = master(monkeypatch, channel)
    device = large_black()
    entities = manager.canopen.slave_entities
    manager.canopen._publish_slave(device, None)
    await asyncio.sleep(0)
    if reason == "reload":
        device.description = SlaveDescription(outputs=(DescribedOutput(0, "out0", "Changed", "light"),))
        manager.canopen._publish_slave(device, None)
        assert sent(manager)[discovery(manager, "light", "out0")]["name"] == "Changed"
        assert set(entities.keys) == {"can_salon_out0"}
    elif reason == "forget":
        entities.forget(set())
        assert not entities.keys
    else:
        await manager.canopen.stop()
    if reason != "stop":
        assert sent(manager)[discovery(manager, "switch", "out0")] is None
    manager.message_bus.send_message.reset_mock()
    for _ in range(30):
        await asyncio.sleep(0)
    manager.message_bus.send_message.assert_not_called()


async def test_live_black_supersedes_stored_description_even_if_one_send_fails(monkeypatch, channel):
    manager = master(monkeypatch, channel)
    device = large_black()
    manager.canopen._publish_slave(device, None)
    await asyncio.sleep(0)
    publish = manager.publish_ha_discovery

    def send(**kwargs):
        if kwargs["id"] == "can_salon_out2":
            raise RuntimeError("failed send")
        publish(**kwargs)

    monkeypatch.setattr(manager, "publish_ha_discovery", send)
    node = SimpleNamespace(outputs={1: 1}, covers={}, fw_version="1.7")
    manager.canopen._publish_slave(device, node)
    await wait_for(lambda: "boneio/test/can_output/can_salon_out1" in sent(manager))
    for i in range(25):
        if i != 2:
            assert sent(manager)[discovery(manager, "switch", f"out{i}")]["device"]["sw_version"] == "1.7"
