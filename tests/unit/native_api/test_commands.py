"""Commands, encoded to the topic and payload the controller already obeys."""

from __future__ import annotations

import asyncio
import functools
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from boneio.components.irrigation.controller import IrrigationController
from boneio.components.template.alarm_panel import (
    ARMED_NIGHT,
    CODE_MISSING,
    CODE_OK,
    AlarmPinCode,
    BoneIOAlarmPanel,
)
from boneio.components.template.gate_cover import BoneIOGateCover
from boneio.components.template.thermostat import BoneIOThermostat
from boneio.core.manager.irrigation import IrrigationManager
from boneio.core.manager.manager import Manager
from boneio.core.native_api.commands import CommandError, commands_for, encode
from boneio.core.native_api.entities import Skipped, describe
from boneio.integration.homeassistant import ha_alarm_panel_availability_message

P = "boneio/blk_test01"

def _entity(catalogue, helper, name):
    return describe(*catalogue[name], helper)


def _refused(entity, command, args) -> str:
    with pytest.raises(CommandError) as err:
        encode(entity, command, args)
    return err.value.code


def _minimal_args(entity, command):
    """Valid args for the command, from the entity's own lists and ranges."""
    public = entity.public
    if command == "set_mode":
        return {"mode": public["modes"][-1]}
    if command == "select_option":
        return {"option": public["options"][0]}
    if command == "set_value":
        return {"value": public.get("min", 0)}
    if command == "set_temperature":
        return {"temperature": public["min_temp"]}
    return {"set_position": {"position": 50}, "set_tilt": {"tilt": 50}}.get(command, {})


def test_an_output_turns_on_off_and_toggles(catalogue, helper):
    e = _entity(catalogue, helper, "switch_output")
    assert e.public["commands"] == ["turn_on", "turn_off", "toggle"]
    assert encode(e, "turn_on", {}) == (f"{P}/cmd/output/out1/set", "ON")
    assert encode(e, "turn_off", {}) == (f"{P}/cmd/output/out1/set", "OFF")
    assert encode(e, "toggle", {}) == (f"{P}/cmd/output/out1/set", "TOGGLE")


def test_groups_virtual_switches_and_can_outputs_toggle_too(catalogue, helper):
    assert encode(_entity(catalogue, helper, "group_switch"), "toggle", {}) == (f"{P}/cmd/group/g2/set", "TOGGLE")
    assert encode(_entity(catalogue, helper, "group_light"), "toggle", {}) == (f"{P}/cmd/group/g1/set", "TOGGLE")
    assert encode(_entity(catalogue, helper, "virtual_switch"), "toggle", {}) == (
        f"{P}/cmd/virtual_switch/away/set", "TOGGLE",
    )
    assert encode(_entity(catalogue, helper, "can_output_led"), "toggle", {}) == (
        f"{P}/cmd/can_output/can_s1_led1/set", "TOGGLE",
    )


def test_a_schedule_cannot_toggle(catalogue, helper):
    # Their handlers take ON and OFF only; the Modbus polling switch would read TOGGLE as off.
    for name in ("schedule_switch", "irrigation_main", "irrigation_switch", "modbus_polling", "modbus_switch"):
        assert _entity(catalogue, helper, name).public["commands"] == ["turn_on", "turn_off"], name
    e = _entity(catalogue, helper, "schedule_switch")
    assert encode(e, "turn_on", {}) == (f"{P}/cmd/schedule/morning/set", "ON")
    assert _refused(e, "toggle", {}) == "unsupported_command"


def test_brightness_goes_out_on_the_light_s_own_scale(catalogue, helper):
    led = _entity(catalogue, helper, "led_output")  # PWM, 0-65535
    assert encode(led, "turn_on", {"brightness": 128}) == (f"{P}/cmd/output/out3/set_brightness", "32896")
    assert encode(led, "turn_on", {"brightness": 255}) == (f"{P}/cmd/output/out3/set_brightness", "65535")
    assert encode(led, "turn_on", {"brightness": 0}) == (f"{P}/cmd/output/out3/set", "OFF")
    assert encode(led, "turn_on", {}) == (f"{P}/cmd/output/out3/set", "ON")
    # A slave boneIO Black's LED is announced on 0-65535 too; the master divides by 257 for CAN.
    slave = _entity(catalogue, helper, "can_output_led")
    assert slave.config["brightness_scale"] == 65535
    assert encode(slave, "turn_on", {"brightness": 128}) == (f"{P}/cmd/can_output/can_s1_led1/set_brightness", "32896")
    remote = _entity(catalogue, helper, "led_remote")  # a light on a remote CAN device, 0-255
    assert encode(remote, "turn_on", {"brightness": 128}) == (f"{P}/cmd/output/lamp/set_brightness", "128")
    plain = _entity(catalogue, helper, "light_output")
    assert _refused(plain, "turn_on", {"brightness": 128}) == "invalid_args"
    for wrong in (256, -1, "128", True, None, float("nan")):
        assert _refused(led, "turn_on", {"brightness": wrong}) == "invalid_args", wrong


def test_a_valve_opens_and_closes(catalogue, helper):
    e = _entity(catalogue, helper, "valve_output")
    assert e.public["commands"] == ["open", "close"]
    assert encode(e, "open", {}) == (f"{P}/cmd/output/out4/set", "ON")
    zone = _entity(catalogue, helper, "irrigation_valve")
    assert encode(zone, "close", {}) == (f"{P}/cmd/irrigation/garden/zone/lawn/set", "OFF")


def test_a_venetian_cover_steps_its_slats(catalogue, helper):
    e = _entity(catalogue, helper, "cover_tilt")
    assert e.public["commands"] == ["open", "close", "stop", "set_position", "set_tilt", "toggle", "toggle_open",
                                    "toggle_close", "tilt_open", "tilt_close", "tilt_step_open", "tilt_step_close"]
    assert encode(e, "tilt_step_open", {}) == (f"{P}/cmd/cover/c2/set", "TILT_STEP_OPEN")
    assert encode(e, "open", {}) == (f"{P}/cmd/cover/c2/set", "open")
    assert encode(e, "set_position", {"position": 40}) == (f"{P}/cmd/cover/c2/pos", "40")
    assert encode(e, "set_tilt", {"tilt": 70.0}) == (f"{P}/cmd/cover/c2/tilt", "70")
    for wrong in ({"tilt": 101}, {"tilt": 50.5}, {}, {"position": 50}):
        assert _refused(e, "set_tilt", wrong) == "invalid_args", wrong
    plain = _entity(catalogue, helper, "cover")
    assert "set_tilt" not in plain.public["commands"] and "tilt_step_open" not in plain.public["commands"]
    assert "toggle_open" in plain.public["commands"]


@pytest.mark.parametrize("command", ["tilt_step_open", "tilt_step_close"])
def test_a_slat_step_takes_its_size(catalogue, helper, command):
    e = _entity(catalogue, helper, "cover_tilt")
    topic, payload = f"{P}/cmd/cover/c2/set", command.upper()
    assert encode(e, command, {}) == (topic, payload)
    assert encode(e, command, {"step": 25}) == (topic, f"{payload} 25")
    assert encode(e, command, {"step": 25.0}) == (topic, f"{payload} 25")
    for wrong in (0, 101, 2.5, "25", True, None):
        assert _refused(e, command, {"step": wrong}) == "invalid_args", wrong
    # No other command takes a step.
    assert encode(e, "tilt_open", {"step": 25}) == (topic, "TILT_OPEN")


def test_a_can_slave_cover_takes_the_same_actions_on_its_own_topic(catalogue, helper):
    e = _entity(catalogue, helper, "can_cover_tilt")
    assert e.public["commands"] == _entity(catalogue, helper, "cover_tilt").public["commands"]
    assert encode(e, "tilt_step_close", {}) == (f"{P}/cmd/can_cover/can_s1_blind/set", "TILT_STEP_CLOSE")
    assert encode(e, "set_position", {"position": 0}) == (f"{P}/cmd/can_cover/can_s1_blind/pos", "0")


def test_a_gate_only_opens_closes_and_stops(catalogue, helper):
    e = _entity(catalogue, helper, "gate")
    assert e.public["commands"] == ["open", "close", "stop"]
    assert encode(e, "stop", {}) == (f"{P}/cmd/cover/gate1/set", "stop")


def test_buttons_press_their_payload(catalogue, helper):
    assert encode(_entity(catalogue, helper, "irrigation_button"), "press", {}) == (
        f"{P}/cmd/irrigation/garden/set", "PAUSE",
    )
    topic, payload = encode(_entity(catalogue, helper, "modbus_button"), "press", {})
    assert topic == f"{P}/cmd/modbus/lg/set"
    assert json.loads(payload) == {"device": "startdhwdisinfection", "value": "1"}


def test_a_modbus_number_and_select_go_through_their_template(catalogue, helper):
    number = _entity(catalogue, helper, "modbus_number")
    topic, payload = encode(number, "set_value", {"value": 45})
    assert topic == f"{P}/cmd/modbus/lg/set"
    assert json.loads(payload) == {"device": "heatingsetpoint", "value": "45"}
    assert json.loads(encode(number, "set_value", {"value": 45.5})[1])["value"] == "45.5"

    platform, config = catalogue["modbus_select"]
    select = describe(platform, config | {"options": [*config["options"], 'a"b']}, helper)
    assert json.loads(encode(select, "select_option", {"option": "Heating"})[1]) == {
        "device": "operatingmode", "value": "Heating",
    }
    assert json.loads(encode(select, "select_option", {"option": 'a"b'})[1])["value"] == 'a"b'
    assert _refused(select, "select_option", {"option": "Turbo"}) == "invalid_args"

    switch = _entity(catalogue, helper, "modbus_switch")
    assert json.loads(encode(switch, "turn_off", {})[1]) == {"device": "heatingcooling", "value": "OFF"}


def test_a_value_outside_the_range_is_refused(catalogue, helper):
    e = _entity(catalogue, helper, "modbus_number")
    for wrong in (99999, 4.9, 60.1, float("inf"), float("nan"), True, "45", None):
        assert _refused(e, "set_value", {"value": wrong}) == "invalid_args", wrong
    assert _refused(e, "set_value", {}) == "invalid_args"


def test_a_number_without_bounds_takes_any_finite_number(catalogue, helper):
    """As the controller's own Modbus write check: a bound the register does not set does not bound."""
    platform, config = catalogue["modbus_number"]
    e = describe(platform, {k: v for k, v in config.items() if k not in ("min", "max")}, helper)
    assert json.loads(encode(e, "set_value", {"value": -1000})[1])["value"] == "-1000"
    assert _refused(e, "set_value", {"value": float("nan")}) == "invalid_args"


def test_settings_of_outputs_and_irrigation_take_a_number(catalogue, helper):
    assert encode(_entity(catalogue, helper, "duration"), "set_value", {"value": 90}) == (
        f"{P}/cmd/output/out1/set_duration", "90",
    )
    multiplier = _entity(catalogue, helper, "irrigation_number")
    assert encode(multiplier, "set_value", {"value": 1.5}) == (f"{P}/cmd/irrigation/garden/multiplier/set", "1.5")
    assert _refused(multiplier, "set_value", {"value": 6}) == "invalid_args"
    assert encode(_entity(catalogue, helper, "irrigation_source"), "select_option", {"option": "well"}) == (
        f"{P}/cmd/irrigation/garden/water_source/set", "well",
    )


def test_a_heat_pump_sets_mode_and_temperature_on_its_own_topics(catalogue, helper):
    pump = _entity(catalogue, helper, "modbus_climate")
    assert pump.public["commands"] == ["set_mode", "set_temperature"]
    mode = pump.public["modes"][0]
    assert encode(pump, "set_mode", {"mode": mode}) == (f"{P}/cmd/modbus/lg/heat_pump/mode/set", mode)
    low = pump.public["min_temp"]
    assert encode(pump, "set_temperature", {"temperature": low}) == (
        f"{P}/cmd/modbus/lg/heat_pump/temperature/set", str(int(low)) if float(low).is_integer() else str(low),
    )
    heater = _entity(catalogue, helper, "modbus_water_heater")
    assert encode(heater, "set_mode", {"mode": "off"}) == (f"{P}/cmd/modbus/lg/heat_pump/dhw_mode/set", "off")
    assert encode(heater, "set_temperature", {"temperature": heater.public["max_temp"]})[0] == (
        f"{P}/cmd/modbus/lg/heat_pump/dhw_temperature/set"
    )
    thermostat = _entity(catalogue, helper, "climate")
    assert encode(thermostat, "set_temperature", {"temperature": 21.5}) == (
        f"{P}/cmd/climate/th1/temperature/set", "21.5",
    )
    assert encode(thermostat, "set_mode", {"mode": "heat"}) == (f"{P}/cmd/climate/th1/mode/set", "heat")
    assert _refused(thermostat, "set_mode", {"mode": "cool"}) == "invalid_args"
    assert _refused(thermostat, "set_temperature", {"temperature": 31}) == "invalid_args"


def test_an_alarm_arms_with_a_code_and_never_with_the_placeholder(catalogue, helper):
    e = _entity(catalogue, helper, "alarm")
    assert e.public["commands"] == ["arm_home", "arm_away", "arm_night", "trigger", "disarm"]
    topic, payload = encode(e, "disarm", {"code": "1234"})
    assert topic == f"{P}/cmd/alarm/alarm1/set"
    assert json.loads(payload) == {"action": "DISARM", "code": "1234"}
    assert json.loads(encode(e, "arm_home", {})[1]) == {"action": "ARM_HOME", "code": ""}
    assert json.loads(encode(e, "arm_away", {"code": '12"}'})[1])["code"] == '12"}'
    assert "REMOTE_CODE" not in encode(e, "trigger", {})[1]
    assert _refused(e, "disarm", {"code": 1234}) == "invalid_args"
    without_codes = describe("alarm_control_panel", ha_alarm_panel_availability_message(
        id="alarm2", name="Shed", config_helper=helper, code="", supported_features=["arm_away"],
    ), helper)
    assert without_codes.public["commands"] == ["arm_away", "disarm"]
    assert encode(without_codes, "arm_away", {}) == (f"{P}/cmd/alarm/alarm2/set", "ARM_AWAY")


def test_an_update_installs(catalogue, helper):
    e = _entity(catalogue, helper, "update")
    assert encode(e, "install", {}) == ("boneio/blk_test01/update/install", "INSTALL")


def test_a_sensor_takes_no_command(catalogue, helper):
    for name in ("temp", "adc", "modbus_sensor", "binary_input_area", "event_input", "security_event", "migration"):
        e = _entity(catalogue, helper, name)
        assert e.public["commands"] == [], name
        assert _refused(e, "turn_on", {}) == "unsupported_command"


def test_args_must_be_an_object_and_unknown_keys_are_ignored(catalogue, helper):
    e = _entity(catalogue, helper, "cover_tilt")
    assert _refused(e, "open", ["position"]) == "invalid_args"
    assert encode(e, "set_position", {"position": 10, "speed": "fast"}) == (f"{P}/cmd/cover/c2/pos", "10")
    assert _refused(e, "dance", {}) == "unsupported_command"


def test_a_template_with_another_placeholder_offers_no_command(catalogue, helper):
    platform, config = catalogue["modbus_number"]
    templated = config | {"command_template": '{"value": {{ value | int }}}'}
    assert commands_for(platform, templated) == []
    platform, config = catalogue["alarm"]
    assert commands_for(platform, config | {"command_template": "{{ action }}{% if code %}x{% endif %}"}) == []


def test_every_described_command_encodes(catalogue, helper):
    for name, (platform, payload) in catalogue.items():
        try:
            e = describe(platform, payload, helper)
        except Skipped:
            continue
        assert e.public["commands"] == commands_for(platform, payload), name
        for command in e.public["commands"]:
            topic, sent = encode(e, command, _minimal_args(e, command))
            assert isinstance(topic, str) and isinstance(sent, str), (name, command)
            assert topic.startswith(f"{P}/"), (name, command)


def test_every_command_topic_a_builder_emits_is_reached(catalogue, helper):
    """A builder adding a command topic the encoder does not know fails here."""
    for name, (platform, payload) in catalogue.items():
        try:
            e = describe(platform, payload, helper)
        except Skipped:
            continue
        announced = {v for k, v in payload.items() if k.endswith("command_topic") or k == "set_position_topic"}
        reached = {encode(e, command, _minimal_args(e, command))[0] for command in e.public["commands"]}
        if platform == "light" and e.public["brightness"]:
            reached.add(encode(e, "turn_on", {"brightness": 1})[0])
        assert announced == reached, name


def _manager(helper):
    """A Manager whose subsystems are mocks, to see where Manager.receive_message sends a command."""
    output = MagicMock(output_type="light", is_remote=False, adjustable_duration_enabled=True, duration_unit="s",
                       adjustable_duration=90)
    for action in ("async_turn_on", "async_turn_off", "async_toggle"):
        setattr(output, action, AsyncMock())
    output.check_interlock.return_value = True
    output.async_send_state = AsyncMock()
    cover = MagicMock()
    for action in ("open", "close", "stop", "toggle", "toggle_open", "toggle_close", "tilt_open", "tilt_close",
                   "tilt_step_open", "tilt_step_close", "set_cover_position"):
        setattr(cover, action, AsyncMock())
    group = MagicMock(output_type="switch")
    group.async_toggle = AsyncMock()
    coordinator = MagicMock()
    coordinator.set_heat_pump = AsyncMock()
    coordinator.write_register = AsyncMock()
    return SimpleNamespace(
        _config_helper=helper, _topic_prefix=helper.topic_prefix, _message_bus=MagicMock(),
        _state_manager=MagicMock(), remote_devices=MagicMock(is_discovery_topic=MagicMock(return_value=False)),
        outputs=MagicMock(get_output=MagicMock(return_value=output),
                          get_output_group=MagicMock(return_value=group)),
        covers=MagicMock(get_cover=MagicMock(return_value=cover), get_controllable=MagicMock(return_value=cover)),
        virtual_switches={"away": SimpleNamespace(async_toggle=AsyncMock())},
        scheduler=MagicMock(), canopen=MagicMock(ha_command=AsyncMock(), ha_cover_command=AsyncMock()),
        modbus=MagicMock(get_all_coordinators=MagicMock(return_value={"lg": coordinator, "sdm": coordinator})),
        output=output, cover=cover, group=group, coordinator=coordinator,
    )


async def test_the_manager_obeys_every_command_that_reaches_it(catalogue, helper):
    """Each command Manager.receive_message handles, sent as encoded, reaches what carries it out."""
    m = _manager(helper)

    async def send(name, command, args=None):
        topic, payload = encode(_entity(catalogue, helper, name), command, args or {})
        await Manager.receive_message(m, topic, payload)

    await send("switch_output", "toggle")
    m.output.async_toggle.assert_awaited_once()
    await send("led_output", "turn_on", {"brightness": 128})
    m.output.set_brightness.assert_called_once_with(32896)
    await send("duration", "set_value", {"value": 90})
    m.output.set_adjustable_duration.assert_called_once_with(90.0)
    m.output.is_remote = True
    m.output.async_set_brightness = AsyncMock()
    await send("led_remote", "turn_on", {"brightness": 128})
    m.output.async_set_brightness.assert_awaited_once_with(128)
    await send("cover_tilt", "open")
    m.cover.open.assert_awaited_once()
    await send("cover_tilt", "tilt_step_open")
    m.cover.tilt_step_open.assert_awaited_once()
    await send("cover_tilt", "set_position", {"position": 40})
    m.cover.set_cover_position.assert_awaited_once_with(40)
    m.cover.tilt_step_close.reset_mock()
    await send("cover_tilt", "tilt_step_close", {"step": 25})
    m.cover.tilt_step_close.assert_awaited_once_with(25)
    await send("group_switch", "toggle")
    await asyncio.sleep(0)
    m.group.async_toggle.assert_awaited_once()
    await send("virtual_switch", "toggle")
    m.virtual_switches["away"].async_toggle.assert_awaited_once()
    await send("schedule_switch", "turn_off")
    m.scheduler.set_enabled.assert_called_once_with("morning", False)
    await send("can_output_led", "turn_on", {"brightness": 255})
    m.canopen.ha_command.assert_awaited_once_with("can_s1_led1", "set_brightness", "65535")
    await send("can_cover_tilt", "tilt_step_close")
    m.canopen.ha_cover_command.assert_awaited_once_with("can_s1_blind", "set", "TILT_STEP_CLOSE")
    await send("modbus_polling", "turn_off")
    m.coordinator.set_polling_enabled.assert_called_once_with(False)
    await send("modbus_climate", "set_mode", {"mode": "heat"})
    m.coordinator.set_heat_pump.assert_awaited_once_with("mode", "heat")
    await send("modbus_number", "set_value", {"value": 45})
    m.coordinator.write_register.assert_awaited_once()
    assert m.coordinator.write_register.await_args.kwargs["value"] == "45"


class _Bus:
    """A message bus that records what each command topic is handed to."""

    def __init__(self):
        self.listeners = {}
        self.send_message = MagicMock()

    async def subscribe_and_listen(self, topic, callback):
        self.listeners[topic] = callback

    async def deliver(self, entity, command, args=None):
        topic, payload = encode(entity, command, args or {})
        return await self.listeners[topic](topic, payload)


async def test_the_template_entities_obey_every_command_on_the_topic_they_listen_to(catalogue, helper):
    bus = _Bus()
    gate = BoneIOGateCover(id="gate1", name="Gate", message_bus=bus, event_bus=MagicMock(), topic_prefix=P)
    for action in ("_cmd_open", "_cmd_close", "_cmd_stop"):
        setattr(gate, action, AsyncMock())
    await gate.start()
    for command in ("open", "close", "stop"):
        await bus.deliver(_entity(catalogue, helper, "gate"), command)
        getattr(gate, f"_cmd_{command}").assert_awaited_once()

    thermostat = BoneIOThermostat(id="th1", name="Salon", sensor_ids=[], output=MagicMock(), message_bus=bus,
                            event_bus=MagicMock(), topic_prefix=P, mode="off", min_temperature=5,
                            max_temperature=30)
    await thermostat.start()
    climate = _entity(catalogue, helper, "climate")
    await bus.deliver(climate, "set_mode", {"mode": "heat"})
    await bus.deliver(climate, "set_temperature", {"temperature": 22.5})
    assert (thermostat._mode, thermostat._target_temperature) == ("heat", 22.5)

    panel = BoneIOAlarmPanel(id="alarm1", name="House", message_bus=bus, event_bus=MagicMock(), topic_prefix=P,
                             zones=[], outputs=[], input_manager=None, codes=[AlarmPinCode("pawel", "1234")],
                             code_arm_required=True)
    for action in ("_arm", "_disarm", "_trigger"):
        setattr(panel, action, AsyncMock())
    await panel.start()
    alarm = _entity(catalogue, helper, "alarm")
    assert await bus.deliver(alarm, "arm_night", {"code": "1234"}) == CODE_OK
    panel._arm.assert_awaited_once_with(ARMED_NIGHT)
    assert await bus.deliver(alarm, "disarm", {}) == CODE_MISSING
    assert await bus.deliver(alarm, "disarm", {"code": "1234"}) == CODE_OK
    panel._disarm.assert_awaited_once()
    await bus.deliver(alarm, "trigger")
    panel._trigger.assert_awaited_once()


async def test_irrigation_obeys_every_command_on_the_topic_it_listens_to(catalogue, helper):
    bus = _Bus()
    ctrl = MagicMock(id="garden", _topic_prefix=P, zones=[SimpleNamespace(id="lawn")], _schedule=[],
                     water_sources=["well", "mains"])
    for topic in ("_cmd_topic", "_setting_cmd_topic", "_zone_cmd_topic", "_zone_duration_cmd_topic"):
        setattr(ctrl, topic, functools.partial(getattr(IrrigationController, topic), ctrl))
    for action in ("handle_main_command", "handle_zone_command", "set_multiplier", "set_water_source",
                   "set_standby"):
        setattr(ctrl, action, AsyncMock())
    await IrrigationManager._subscribe_controller(_irrigation_manager(bus), ctrl)
    await bus.deliver(_entity(catalogue, helper, "irrigation_main"), "turn_on")
    ctrl.handle_main_command.assert_awaited_once_with("ON")
    await bus.deliver(_entity(catalogue, helper, "irrigation_button"), "press")
    ctrl.handle_main_command.assert_awaited_with("PAUSE")
    await bus.deliver(_entity(catalogue, helper, "irrigation_valve"), "open")
    ctrl.handle_zone_command.assert_awaited_once_with("lawn", "ON")
    await bus.deliver(_entity(catalogue, helper, "irrigation_switch"), "turn_on")
    ctrl.set_standby.assert_awaited_once_with(True)
    await bus.deliver(_entity(catalogue, helper, "irrigation_number"), "set_value", {"value": 1.5})
    ctrl.set_multiplier.assert_awaited_once_with(1.5)
    await bus.deliver(_entity(catalogue, helper, "irrigation_source"), "select_option", {"option": "mains"})
    ctrl.set_water_source.assert_awaited_once_with("mains")


def _irrigation_manager(bus):
    manager = IrrigationManager.__new__(IrrigationManager)
    manager._manager = SimpleNamespace(message_bus=bus)
    manager._topic_handlers, manager._subscribed_topics = {}, set()
    return manager


async def test_an_update_installs_through_the_handler_that_listens(catalogue, helper):
    bus = _Bus()
    manager = SimpleNamespace(update_manager=SimpleNamespace(handle_install_command=AsyncMock()))
    topic, _ = encode(_entity(catalogue, helper, "update"), "install", {})
    await bus.subscribe_and_listen(topic, lambda t, p: Manager._handle_update_install_command(manager, t, p))
    await bus.deliver(_entity(catalogue, helper, "update"), "install")
    manager.update_manager.handle_install_command.assert_awaited_once_with("INSTALL")
