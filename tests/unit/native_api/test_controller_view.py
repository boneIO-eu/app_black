"""What another controller sees and may command, and entities hidden from Home Assistant, live.

The transitions run through the real cover, input and virtual switch managers,
with Home Assistant and another controller connected at the same time.
"""

from __future__ import annotations

import asyncio
import sys
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

sys.modules.setdefault("gpiod", MagicMock())
sys.modules.setdefault("gpiod.line", sys.modules["gpiod"].line)

from boneio.components.cover.remote import RemoteCoverOutput
from boneio.components.input import binary_sensor as binary_sensor_module
from boneio.components.input import event as event_module
from boneio.components.output.remote import RemoteOutputBase
from boneio.core.auth.api_keys import ApiKey, KeyScope
from boneio.core.manager import covers as covers_module
from boneio.core.manager import inputs as inputs_module
from boneio.core.manager.covers import CoverManager
from boneio.core.manager.inputs import InputManager
from boneio.core.manager.manager import Manager
from boneio.core.manager.virtual_switches import VirtualSwitchManager
from boneio.core.messaging.composite import CompositeMessageBus
from boneio.core.messaging.local import LocalMessageBus
from boneio.core.native_api import bus as bus_module
from boneio.core.native_api.areas import target_of
from boneio.core.native_api.bus import Client, NativeApiBus
from boneio.core.native_api.commands import CommandError
from tests.mocks import area_controller

from .conftest import A_KEY, make_helper, received

CONTROLLER = KeyScope.CONTROLLER
CONTROLLER_KEY = ApiKey("b-key", "b", "pawel", CONTROLLER, "", "", "")
PREFIX = "boneio/blk_test01"
UID = "boneio_blk_test01_"


def _ids(snapshot: dict) -> set[str]:
    """Of the entities told; the clock every controller is told of is left out."""
    return {e["id"] for e in snapshot["entities"] if "clock" not in e}


def _types(messages: list[dict]) -> list[str]:
    return [m["type"] for m in messages]


# The view, on the bus alone.


def test_home_assistant_sees_what_it_saw(bus):
    for name in bus.profile:
        bus.announce(name)
    before = bus.native.snapshot()
    assert len(before["entities"]) == len(bus.profile) - 2             # a remote output, and a text sensor

    hidden = dict(bus.profile["binary_input_area"][2], unique_id="hidden", _boneio={
        "source": "input", "id": "in9", "area": "salon", "parent": None})
    bus.native.announce_hidden("homeassistant/binary_sensor/blk_test01/in9/config", hidden)
    assert bus.native.snapshot() == bus.native.snapshot(scope=KeyScope.INTEGRATION) == before
    assert received(bus.connect()) == [before]
    assert "hidden" in _ids(bus.native.snapshot(scope=CONTROLLER))
    # The one field added, and nothing that says an entity is hidden.
    ids = {e["id"]: e["config_id"] for e in before["entities"]}
    assert ids[bus.entity_id("switch_output")] == ids[bus.entity_id("duration")] == "out1"
    assert not any("hidden" in e for e in bus.native.snapshot(scope=CONTROLLER)["entities"])


def test_a_controller_sees_no_modbus_can_alarm_or_update(bus):
    for name in bus.profile:
        bus.announce(name)
    snapshot = bus.native.snapshot(scope=CONTROLLER)
    assert _ids(snapshot) == {bus.entity_id(name) for name in (
        "switch_output", "light_output", "led_output", "valve_output", "group_light", "group_switch",
        "virtual_switch", "event_input", "binary_input_area", "cover", "cover_tilt",
    )}
    named = {e["device"] for e in snapshot["entities"]}
    assert {d["id"] for d in snapshot["devices"]} == named


def test_what_a_controller_does_not_see_changes_without_it(bus):
    client = bus.connect(scope=CONTROLLER)
    received(client)
    for name in ("modbus_sensor", "can_module_input", "can_output_led", "alarm", "update"):
        bus.announce(name)
    bus.publish(f"{PREFIX}/modbus/sdm/0", {"voltage_phase1": 230.0})
    bus.publish(f"{PREFIX}/input/cim1_in1", '{"event_type": "single"}')
    assert received(client) == []


def test_a_hidden_input_reaches_a_controller_and_not_home_assistant(bus):
    ha, other = bus.connect(), bus.connect(scope=CONTROLLER)
    received(ha), received(other)

    bus.hide("binary_input_area")
    bus.hide("event_input")
    bus.publish(f"{PREFIX}/input/in2", "pressed", retain=True)
    bus.publish(f"{PREFIX}/input/in1", '{"event_type": "single"}')

    assert received(ha) == []
    messages = received(other)
    assert _types(messages) == ["device_updated", "entity_added", "entity_added", "event", "state", "state"]
    assert messages[0]["device"]["id"] == "blk_test01_input_in2"
    assert messages[1]["entity"]["config_id"] == "in2"
    assert messages[4]["state"]["on"] is True

    (snapshot,) = received(bus.connect())
    assert snapshot["entities"] == [] and [d["kind"] for d in snapshot["devices"]] == ["controller"]
    (snapshot,) = received(bus.connect(scope=CONTROLLER))
    assert _ids(snapshot) == {bus.entity_id("binary_input_area"), bus.entity_id("event_input")}
    # A filter is no way round the view.
    (snapshot,) = received(bus.connect([bus.entity_id("event_input")]))
    assert snapshot["entities"] == []


async def test_a_command_outside_the_view_is_unknown_entity(bus):
    outside = {"alarm": "disarm", "update": "install", "irrigation_button": "press", "modbus_button": "press",
               "modbus_number": "set_value", "duration": "set_value", "gate": "open", "can_output_led": "turn_on",
               "schedule_switch": "turn_on", "irrigation_valve": "open"}
    for name in (*outside, "switch_output"):
        bus.announce(name)
    bus.hide("cover")
    bus.native._deliver = deliver = AsyncMock()

    for name, command in outside.items():
        with pytest.raises(KeyError):
            await bus.native.command(CONTROLLER_KEY, bus.entity_id(name), command, {"value": 40, "code": "x"})
    with pytest.raises(KeyError):
        await bus.native.command(A_KEY, bus.entity_id("cover"), "open", {})
    deliver.assert_not_called()

    await bus.native.command(CONTROLLER_KEY, bus.entity_id("cover"), "open", {})
    await bus.native.command(CONTROLLER_KEY, bus.entity_id("switch_output"), "toggle", {})
    assert [c.args for c in deliver.call_args_list] == [
        (f"{PREFIX}/cmd/cover/c1/set", "open"), (f"{PREFIX}/cmd/output/out1/set", "TOGGLE")]
    off = ApiKey("b", "b", "pawel", CONTROLLER, "", "", "", permissions={"control": False})
    with pytest.raises(CommandError) as err:
        await bus.native.command(off, bus.entity_id("cover"), "open", {})
    assert err.value.code == "not_permitted"


def test_the_socket_gives_a_client_the_view_of_its_key(native_client):
    nc = native_client
    for name in ("switch_output", "alarm"):
        nc.bus.announce(name)
    nc.bus.hide("cover")
    headers = {"Authorization": f"Bearer {nc.secrets[CONTROLLER]}"}
    with nc.tc.websocket_connect("wss://testserver/api/native/ws", headers=headers) as ws:
        ws.receive_json()
        ws.send_json({"type": "subscribe", "version": 1})
        assert _ids(ws.receive_json()) == {nc.bus.entity_id("switch_output"), nc.bus.entity_id("cover")}
        assert ws.receive_json()["entity"] == "blk_test01_clock"
        ws.send_json({"type": "command", "id": 1, "entity": nc.bus.entity_id("alarm"), "command": "disarm"})
        assert ws.receive_json() == {"type": "result", "id": 1, "ok": False, "error": "unknown_entity"}


def test_an_area_cannot_be_set_on_what_home_assistant_does_not_see(bus):
    bus.hide("cover")
    assert target_of(bus.native.entities, "blk_test01_cover_c1") is None
    bus.announce("cover")
    assert target_of(bus.native.entities, "blk_test01_cover_c1") == ("cover", "cover", "c1")


def test_entities_route_and_mcp_leave_hidden_out(bus, monkeypatch):
    from boneio.webui.routes import config_core, entities, mcp, native_api

    bus.announce("switch_output")
    bus.hide("cover_tilt")
    state = SimpleNamespace(config_helper=SimpleNamespace(native_api_enabled=True))
    monkeypatch.setattr(config_core, "_get_app_state", lambda: state)
    native_api.set_native_bus(bus.native)
    try:
        switch, cover = bus.entity_id("switch_output"), bus.entity_id("cover_tilt")
        assert _ids(asyncio.run(entities.list_entities())) == {switch}
        assert asyncio.run(entities.list_entities(cover))["entities"] == []
        assert _ids(mcp._snapshot()) == {switch} and mcp._snapshot([cover])["entities"] == []
    finally:
        native_api.set_native_bus(None)


# Two views of one entity share what is kept of it.


def test_a_snapshot_for_one_kind_takes_no_change_from_the_other(bus):
    bus.announce("switch_output")
    topic = f"{PREFIX}/output/out1"
    ha = bus.connect()
    received(ha)
    bus.publish(topic, {"state": "ON"}, retain=True)
    other = bus.connect(scope=CONTROLLER)
    assert [m["state"] for m in received(ha)] == [{"on": True}]
    received(other)
    bus.publish(topic, {"state": "OFF"}, retain=True)
    assert [m["state"]["on"] for m in received(ha)] == [m["state"]["on"] for m in received(other)] == [False]


def test_a_state_waiting_when_an_entity_is_hidden_is_not_sent_after_its_removal(bus):
    bus.announce("switch_output")
    ha, other = bus.connect(), bus.connect(scope=CONTROLLER)
    received(ha), received(other)
    bus.publish(f"{PREFIX}/output/out1", {"state": "ON"}, retain=True)
    bus.hide("switch_output")
    assert received(ha) == [{"type": "entity_removed", "entity": bus.entity_id("switch_output")}]
    assert _types(received(other)) == ["state"]


def test_a_device_is_told_to_those_who_see_something_on_it(bus):
    """A device already known through a hidden entity is new to Home Assistant with the first one it sees there."""
    bus.hide("switch_output")
    ha, other = bus.connect(), bus.connect(scope=CONTROLLER)
    received(ha), received(other)

    bus.announce("duration")                                           # a number: Home Assistant's only
    messages = received(ha)
    assert _types(messages) == ["device_updated", "entity_added", "state"]
    assert messages[0]["device"]["id"] == "blk_test01_output_out1"
    assert received(other) == []


async def test_an_entity_of_the_same_id_shown_on_the_topic_keeps_its_announcement(bus, monkeypatch):
    """An output and a hidden virtual switch may share an id, and so a discovery topic."""
    monkeypatch.setattr(bus_module, "QUIET_SECONDS", 0.05)
    topic = bus.discovery_topic("switch_output")
    bus.announce("switch_output")
    bus.native.announce_hidden(topic, bus.profile["virtual_switch"][2])
    ids = {bus.entity_id("switch_output"), bus.entity_id("virtual_switch")}
    assert _ids(bus.native.snapshot(scope=CONTROLLER)) == ids

    bus.native.announce_hidden(topic, None)
    await asyncio.sleep(0.2)
    assert _ids(bus.native.snapshot(scope=CONTROLLER)) == {bus.entity_id("switch_output")}
    bus.publish(topic, None, retain=True)
    await asyncio.sleep(0.2)
    assert bus.native.entities == ()


def test_a_controller_alone_leaves_no_stale_cause_on_what_it_does_not_see(bus):
    from boneio.core.cause import caused

    bus.announce("schedule_switch")
    entity, topic = bus.entity_id("schedule_switch"), bus.profile["schedule_switch"][2]["state_topic"]
    first = bus.connect()
    bus.publish(topic, "ON", retain=True)
    bus.native.clients.discard(first)
    with caused("api"):
        bus.publish(topic, "OFF", retain=True)
    bus.connect(scope=CONTROLLER)
    with caused("panel"):
        bus.publish(topic, "ON", retain=True)
    assert bus.native.last_cause(entity)["kind"] == "panel"


def test_showing_forgets_the_cause_of_a_change_made_while_hidden(bus):
    from boneio.core.cause import caused

    bus.hide("switch_output")
    bus.connect(scope=CONTROLLER)
    with caused("panel"):
        bus.publish(f"{PREFIX}/output/out1", {"state": "ON"}, retain=True)
    bus.announce("switch_output")
    assert bus.native.last_cause(bus.entity_id("switch_output")) is None


# Live, through the managers.


#: section -> (its entry, the entity's unique id, its discovery platform). The entry is hidden or shown.
THINGS = {
    "event": ({"id": "btn", "pin": "P8_30", "name": "Button", "area": "salon",
               "device_class": "motion"}, f"{UID}inputbtn", "event"),
    "binary_sensor": ({"id": "door", "pin": "P8_31", "name": "Door"}, f"{UID}inputdoor", "binary_sensor"),
    "cover": ({"id": "blind", "name": "Blind", "open_relay": "up", "close_relay": "down", "open_time": "10s",
               "close_time": "10s", "restore_state": False}, f"{UID}coverblind", "cover"),
    "cover_group": ({"id": "all", "name": "All", "covers": ["blind", "shade"]}, f"{UID}coverall", "cover"),
    "virtual_switch": ({"id": "away", "name": "Away"}, f"{UID}virtual_switchaway", "switch"),
}
#: The other cover of the group, which has to have two.
SHADE = {**THINGS["cover"][0], "id": "shade", "name": "Shade", "open_relay": "up2", "close_relay": "down2"}
#: What has a device of its own.
WITH_DEVICE = {"event", "cover", "cover_group"}


class Broker(LocalMessageBus):
    """What the broker would get."""

    def __init__(self) -> None:
        super().__init__()
        self.got: list[tuple[str, object]] = []

    def send_message(self, topic, payload, retain=False, qos=0):
        self.got.append((topic, payload))


def _make(config: dict, native_api: bool = True, child_devices: bool = False) -> SimpleNamespace:
    """A controller with the managers whose entities can be hidden, set up from ``config``."""
    helper = make_helper(native_api_enabled=native_api, ha_child_devices=child_devices)
    helper.get_config = lambda *_, **__: config
    composite, broker, native = CompositeMessageBus(), Broker(), None
    composite.add_bus(broker)
    if native_api:
        composite.add_bus(native := NativeApiBus(helper))
    mgr = Manager.__new__(Manager)
    mgr._config_helper = helper
    mgr._topic_prefix = helper.topic_prefix
    mgr._message_bus = composite
    mgr.send_message = composite.send_message
    mgr._event_bus = MagicMock()
    mgr._state_manager = MagicMock(get=lambda attr_type=None, attr=None, default_value=None: default_value)
    mgr._pending_delayed_actions = {}
    relays = {name: MagicMock(id=name) for name in ("up", "down", "up2", "down2")}
    for relay in relays.values():
        relay.id = relay._mock_name or relay.id
    mgr.outputs = MagicMock(get_output=relays.get)
    mgr.parse_actions = lambda pin, actions: actions

    def entries(section):
        return [dict(e) for e in config.get(section, ())]

    mgr.covers = CoverManager(mgr, entries("cover"))
    mgr.covers._configure_cover_groups()
    mgr.virtual_switches = VirtualSwitchManager(mgr, entries("virtual_switch"))
    mgr.inputs = InputManager(mgr, entries("event"), entries("binary_sensor"))

    async def announce():
        mgr.virtual_switches.publish_discovery()
        await mgr.inputs.send_ha_autodiscovery()
        await mgr.covers.send_ha_autodiscovery()

    async def reload():
        """What saving the sections in the panel reloads."""
        mgr.covers.reload_covers()
        mgr.covers.reload_cover_groups()
        await mgr.virtual_switches.reload(config.get("virtual_switch"))
        await mgr.inputs.reload_inputs()

    return SimpleNamespace(mgr=mgr, helper=helper, native=native, broker=broker, config=config,
                           announce=announce, reload=reload)


@pytest.fixture
def make(monkeypatch):
    for module in (binary_sensor_module, event_module):
        monkeypatch.setattr(module, "get_gpio_manager", MagicMock())
    monkeypatch.setattr("boneio.hardware.gpio.input.get_gpio_manager", MagicMock())
    monkeypatch.setattr(inputs_module, "DISCOVERY_REMOVAL_PAUSE", 0)
    monkeypatch.setattr(bus_module, "QUIET_SECONDS", 0.05)
    return _make


async def _house(make, section: str, child_devices: bool = False, **changes) -> SimpleNamespace:
    """Every thing of THINGS, ``changes`` on the entry of ``section``, announced, with both kinds connected."""
    config = {name: [dict(entry)] for name, (entry, _, _) in THINGS.items()}
    config[section][0].update(changes)
    config["cover"].append(dict(SHADE))
    house = make(config, child_devices=child_devices)
    await house.announce()
    await house.mgr.virtual_switches.republish_states()
    house.mgr.covers._broadcast_all_states()
    entry, house.uid, platform = THINGS[section]
    house.topic = f"homeassistant/{platform}/blk_test01/{entry['id']}/config"
    house.entry = config[section][0]
    for name, scope in (("ha", KeyScope.INTEGRATION), ("other", CONTROLLER)):
        client = Client(scope=scope)
        house.native.clients.add(client)
        house.native.subscribe(client, None)
        setattr(house, name, client)
        setattr(house, f"{name}_first", received(client)[0])
    house.broker.got.clear()
    return house


async def _quiet() -> None:
    await asyncio.sleep(0.2)


@pytest.mark.parametrize("section", THINGS)
async def test_hiding_and_showing_live(make, section):
    house = await _house(make, section)
    everything = {uid for _, uid, _ in THINGS.values()} | {f"{UID}covershade"}
    assert _ids(house.ha_first) == _ids(house.other_first) == everything
    assert house.helper.is_topic_in_autodiscovery(house.topic)

    house.entry["show_in_ha"] = False
    await house.reload()
    assert received(house.ha) == [{"type": "entity_removed", "entity": house.uid}]
    assert received(house.other) == []
    assert {payload for topic, payload in house.broker.got if topic == house.topic} == {None}
    assert not house.helper.is_topic_in_autodiscovery(house.topic)
    # The removal the emptied topic scheduled is off, and what is resent from the cache shows nothing.
    house.mgr.resend_autodiscovery()
    await house.reload()
    await _quiet()
    assert received(house.ha) == received(house.other) == []
    assert _ids(house.native.snapshot()) == everything - {house.uid}
    assert _ids(house.native.snapshot(scope=CONTROLLER)) == everything

    house.entry["show_in_ha"] = True
    await house.reload()
    messages = received(house.ha)
    assert _types(messages) == ["device_updated"] * (section in WITH_DEVICE) + ["entity_added", "state"]
    if section in WITH_DEVICE:
        assert messages[0]["device"]["id"] == messages[1]["entity"]["device"]
    shown = next(e for e in house.ha_first["entities"] if e["id"] == house.uid)
    assert messages[-2]["entity"] | {"state": messages[-1]["state"], "available": messages[-1]["available"]} == shown
    await _quiet()
    assert received(house.ha) == received(house.other) == []
    assert house.helper.is_topic_in_autodiscovery(house.topic)


@pytest.mark.parametrize("section", THINGS)
@pytest.mark.parametrize("shown", [True, False])
async def test_deleting_live(make, section, shown):
    house = await _house(make, section, show_in_ha=shown)
    assert (house.uid in _ids(house.ha_first)) is shown and house.uid in _ids(house.other_first)

    if section == "cover":
        house.config["cover_group"].clear()                              # it would turn unavailable
        await house.reload()
        await _quiet()
        received(house.ha), received(house.other)
    house.config[section].remove(house.entry)
    await house.reload()
    assert received(house.ha) == received(house.other) == []             # the quiet period
    await _quiet()
    removed = [{"type": "entity_removed", "entity": house.uid}]
    assert received(house.other) == removed
    assert received(house.ha) == (removed if shown else [])
    assert house.uid not in house.native._entities
    if not shown:
        assert house.topic not in dict(house.broker.got)


@pytest.mark.parametrize("section", THINGS)
async def test_hidden_discovery_never_reaches_the_broker(make, section):
    house = await _house(make, section, show_in_ha=False)
    cached = [m["topic"] for m in house.helper.autodiscovery_msgs]
    await house.announce()
    house.entry["name"] = "Renamed"
    await house.reload()
    assert house.topic not in cached and not house.helper.is_topic_in_autodiscovery(house.topic)
    assert house.topic not in dict(house.broker.got)
    # The one it is for hears of the change.
    assert received(house.ha) == []
    (updated,) = [m for m in received(house.other) if m["type"] == "entity_updated"]
    assert updated["entity"]["name"] == "Renamed"


@pytest.mark.parametrize("section", ["event", "cover", "cover_group"])
async def test_a_hidden_thing_moved_to_another_area_stays(make, section):
    house = await _house(make, section, show_in_ha=False, area=None)
    house.entry["area"] = "salon"
    await house.reload()
    await _quiet()
    assert received(house.ha) == []
    assert "entity_removed" not in _types(received(house.other))
    (entity,) = house.native.snapshot([house.uid], scope=CONTROLLER)["entities"]
    assert entity["area"] == "salon"


@pytest.mark.parametrize(("before", "after", "told"), [
    (True, False, ["entity_removed"]),
    (False, True, ["device_updated", "entity_added", "state"]),
    (False, False, []),
])
async def test_an_input_changing_kind_and_visibility_at_once(make, before, after, told):
    house = await _house(make, "event", show_in_ha=before)
    house.config["binary_sensor"].append({**house.config["event"].pop(), "show_in_ha": after})
    await house.reload()
    await _quiet()
    assert _types(received(house.ha)) == told
    messages = received(house.other)
    assert _types(messages) == ["entity_updated", "state"]
    assert messages[0]["entity"]["platform"] == "binary_sensor"


async def test_an_input_changing_kind_and_hidden_at_once_stays_hidden_with_child_devices(make):
    house = await _house(make, "event", child_devices=True)
    house.config["binary_sensor"].append({**house.config["event"].pop(), "show_in_ha": False})
    await house.reload()
    house.mgr.resend_autodiscovery()
    await _quiet()
    assert not house.helper.is_topic_in_autodiscovery(house.topic)
    assert [payload for topic, payload in house.broker.got if topic == house.topic] == [None]
    assert house.uid not in _ids(house.native.snapshot())
    assert house.uid in _ids(house.native.snapshot(scope=CONTROLLER))


@pytest.mark.parametrize("section", ["event", "binary_sensor"])
async def test_a_hidden_input_nothing_changed_on_is_not_logged_as_changed(make, section, caplog):
    house = await _house(make, section, show_in_ha=False)
    caplog.set_level("DEBUG", logger=inputs_module.__name__)
    await house.reload()
    assert "HA-relevant fields changed" not in caplog.text
    house.entry["name"] = "Renamed"
    await house.reload()
    assert caplog.text.count("HA-relevant fields changed") == 1


# Groups: one with a member of another device would pass that device on.


def _remote_cover(cover_id: str, source: str) -> RemoteCoverOutput:
    cover = RemoteCoverOutput(id=cover_id, name=cover_id, device_id="dev", cover_id="c", remote_source=source,
                              event_bus=MagicMock())
    return cover


async def _cover_group(make) -> SimpleNamespace:
    house = await _house(make, "cover_group")
    house.mgr.covers._covers |= {"far": _remote_cover("far", "mqtt"), "slave": _remote_cover("slave", "can")}

    async def regroup(*members):
        house.entry["covers"] = [*members, "shade"]
        house.mgr.covers.reload_cover_groups()

    house.regroup, house.own, house.command = regroup, "blind", "open"
    return house


async def _output_group(make) -> SimpleNamespace:
    """A real output manager, with a remote output and one on a CAN slave beside its own."""
    ctl = await area_controller.build()
    ctl.helper._native_api_enabled = True
    config = {"output": area_controller.OUTPUTS, "output_group": [{"id": "all", "outputs": ["out1"]}]}
    ctl.helper.get_config = lambda *_, **__: config
    native, broker, composite = NativeApiBus(ctl.helper), Broker(), CompositeMessageBus()
    composite.add_bus(broker)
    composite.add_bus(native)
    ctl.mgr._message_bus, ctl.mgr.send_message = composite, composite.send_message
    ctl.mgr.outputs._outputs |= {
        name: RemoteOutputBase(id=name, name=name, device_id="dev", output_id="o", remote_source=source,
                               event_bus=MagicMock(), message_bus=composite, topic_prefix=ctl.helper.topic_prefix)
        for name, source in (("far", "mqtt"), ("slave", "can"))
    }

    async def regroup(*members):
        config["output_group"][0]["outputs"] = list(members)
        lost = pytest.raises(RuntimeError, match="'nowhere' not found") if "nowhere" in members else nullcontext()
        with lost:
            await ctl.mgr.outputs.reload_outputs()
        # A full announcement reads the group again.
        await ctl.mgr.outputs.send_ha_autodiscovery()

    await regroup("out1")
    house = SimpleNamespace(mgr=ctl.mgr, native=native, broker=broker, regroup=regroup, own="out1",
                            command="turn_on", uid="boneio_blk0001_groupall")
    for name, scope in (("ha", KeyScope.INTEGRATION), ("other", CONTROLLER)):
        client = Client(scope=scope)
        native.clients.add(client)
        native.subscribe(client, None)
        setattr(house, name, client)
        setattr(house, f"{name}_first", received(client)[0])
    return house


def _of(messages: list[dict], uid: str) -> list[str]:
    """The kinds of the messages about one entity."""
    return [m["type"] for m in messages
            if m.get("entity") == uid or (isinstance(m.get("entity"), dict) and m["entity"]["id"] == uid)]


@pytest.mark.parametrize("build", [_cover_group, _output_group])
@pytest.mark.parametrize("member", ["far", "slave", "nowhere"])
async def test_a_group_with_a_member_not_its_own_is_not_passed_on(make, build, member):
    house = await build(make)
    assert house.uid in _ids(house.ha_first) & _ids(house.other_first)

    await house.regroup(house.own, member)
    await _quiet()
    assert _of(received(house.other), house.uid) == ["entity_removed"]
    assert not {"entity_removed", "entity_added"} & set(_of(received(house.ha), house.uid))
    assert house.uid in _ids(house.native.snapshot())
    assert house.uid not in _ids(house.native.snapshot(scope=CONTROLLER))
    house.native._deliver = deliver = AsyncMock()
    with pytest.raises(KeyError):
        await house.native.command(CONTROLLER_KEY, house.uid, house.command, {})
    deliver.assert_not_called()
    await house.native.command(A_KEY, house.uid, house.command, {})
    deliver.assert_called_once()

    await house.regroup(house.own)
    await _quiet()
    assert _of(received(house.other), house.uid) == ["entity_added", "state"]
    assert not {"entity_removed", "entity_added"} & set(_of(received(house.ha), house.uid))


async def test_a_cover_replaced_by_a_remote_one_takes_its_group_out_of_view(make):
    """The group's own entry did not change, so its reload keeps it as it is."""
    house = await _cover_group(make)
    house.config["cover"].clear()
    with pytest.raises(RuntimeError, match="cover group 'all': none of its covers exists"):
        house.mgr.covers.reload_covers()
    assert _of(received(house.other), house.uid)[0] == "entity_removed"
    house.mgr.covers._covers["blind"] = _remote_cover("blind", "mqtt")
    house.mgr.covers.refresh_cover_groups()
    assert house.uid not in _ids(house.native.snapshot(scope=CONTROLLER))
    assert house.uid in _ids(house.native.snapshot())


async def test_a_cover_changing_type_while_hidden_stays(make):
    house = await _house(make, "cover", show_in_ha=False)
    house.entry.update(platform="venetian", tilt_duration="1s")
    await house.reload()
    await _quiet()
    messages = [m for m in received(house.other) if m.get("entity") == house.uid or m["type"] == "entity_updated"]
    assert "entity_removed" not in _types(messages)
    (entity,) = house.native.snapshot([house.uid], scope=CONTROLLER)["entities"]
    assert entity["tilt"] is True


@pytest.mark.parametrize("change", ["hide", "delete"])
async def test_a_virtual_switch_going_leaves_an_output_of_its_id(make, bus, change):
    """Both announce on one topic; the one announced last holds it."""
    house = await _house(make, "virtual_switch")
    output = {**bus.profile["switch_output"][2], "unique_id": f"{UID}outputaway"}
    house.mgr.publish_ha_discovery(id="away", ha_type="switch", payload=output)
    house.broker.got.clear()
    if change == "hide":
        house.entry["show_in_ha"] = False
    else:
        house.config["virtual_switch"].clear()
    await house.mgr.virtual_switches.reload(house.config["virtual_switch"])
    await _quiet()
    assert house.helper.is_topic_in_autodiscovery(house.topic)
    assert (house.topic, None) not in house.broker.got
    # The switch itself goes, from whoever it is not for any more.
    for scope in (KeyScope.INTEGRATION, CONTROLLER):
        left = _ids(house.native.snapshot(scope=scope))
        assert f"{UID}outputaway" in left
        assert (house.uid in left) is (change == "hide" and scope is CONTROLLER)


async def test_remote_entities_are_offered_to_nobody(make, bus):
    """Nor passed on: a controller is not offered another controller's cover, shown to Home Assistant or not."""
    from boneio.components.input.threshold import ThresholdInput

    house = await _house(make, "cover")
    for cover_id, shown in (("far", True), ("far_hidden", False)):
        house.mgr.covers._covers[cover_id] = RemoteCoverOutput(
            id=cover_id, name=cover_id, device_id="blk_other", cover_id="c", remote_source="mqtt",
            event_bus=MagicMock(), show_in_ha=shown)
    house.mgr.inputs._inputs["level"] = ThresholdInput(
        id="level", name="Level", sensor_id="adc1", event_bus=MagicMock(), actions={},
        show_in_ha=False)
    await house.announce()
    assert _ids(house.native.snapshot()) == _ids(house.ha_first)
    assert _ids(house.native.snapshot(scope=CONTROLLER)) == _ids(house.other_first)
    with pytest.raises(KeyError):
        await house.native.command(CONTROLLER_KEY, f"{UID}coverfar", "open", {})

    bus.announce("remote_output")
    bus.hide("remote_output")
    assert _ids(bus.native.snapshot(scope=CONTROLLER)) == _ids(bus.native.snapshot()) == set()


async def test_a_remote_cover_shown_in_ha_does_not_stop_what_is_announced_after_it(make):
    house = await _house(make, "cover")
    far = RemoteCoverOutput(id="far", name="far", device_id="dev", cover_id="c", remote_source="esphome_api",
                            event_bus=MagicMock(), show_in_ha=True)
    house.mgr.covers._covers = {"far": far, **house.mgr.covers._covers}
    house.broker.got.clear()
    await house.mgr.covers.send_ha_autodiscovery()
    topics = [topic for topic, payload in house.broker.got if payload is not None]
    assert house.topic in topics
    assert not [topic for topic in topics if "far" in topic]


async def test_the_screen_s_own_button_is_no_input_of_another_controller(make):
    house = await _house(make, "event")
    button = house.mgr.inputs._configure_event_sensor(gpio={"id": "oled_button", "show_in_ha": False}, pin="P9_41")
    house.mgr.inputs._inputs["oled_button"] = button
    await house.announce()
    assert received(house.other) == []


async def test_without_the_native_api_nothing_is_built_for_what_is_hidden(make, monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("a payload was built")

    from boneio.integration import homeassistant

    for module, name in ((inputs_module, "ha_event_availabilty_message"),
                         (inputs_module, "ha_binary_sensor_availabilty_message"),
                         (covers_module, "ha_cover_availabilty_message"),
                         (homeassistant, "ha_switch_availabilty_message")):
        monkeypatch.setattr(module, name, boom)
    house = make({name: [{**entry, "show_in_ha": False}] for name, (entry, _, _) in THINGS.items()}, native_api=False)
    await house.announce()
    await house.reload()
    house.config.update({name: [] for name in THINGS})
    await house.reload()
    assert not [topic for topic, _ in house.broker.got if topic.startswith("homeassistant/")]


async def test_a_hidden_thing_the_native_api_cannot_describe_is_still_set_up(make, monkeypatch, caplog):
    monkeypatch.setattr(bus_module, "describe", MagicMock(side_effect=ValueError("boom")))
    house = make({"event": [{**THINGS["event"][0], "show_in_ha": False}]})
    assert "btn" in house.mgr.inputs._inputs
    assert "boom" in caplog.text
