"""An output taken out of the configuration while something has it on: nobody turns it on again by putting it back.

Real managers on a real config.yaml and state.json, relays on a stand-in for
the expander that keeps its pins over a restart of the application, as the
real one does.
"""

from __future__ import annotations

import asyncio
import json
import random
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml

from boneio.components.output.mcp import MCPOutput
from boneio.core.config.config_helper import ConfigHelper
from boneio.core.events import EventBus
from boneio.core.manager import outputs as outputs_module
from boneio.core.manager.irrigation import IrrigationManager
from boneio.core.manager.manager import Manager
from boneio.core.manager.outputs import OutputManager
from boneio.core.manager.templates import TemplateManager
from boneio.core.messaging.local import LocalMessageBus
from boneio.core.state import StateManager
from boneio.integration.interlock import SoftwareInterlockManager
from tests.unit.core.test_output_auto_off_reload import Expander
from tests.unit.core.test_template_reload_keeps_running import ALARM, GARDEN, GATE, HEATING, PIN, until

NAMES = ("siren", "lamp", "heater", "motor", "valve_1", "valve_2", "pump")
LOUD = {**ALARM, "arming_time": "0s", "trigger_time": "10min", "outputs": [{"id": "siren"}, {"id": "lamp", "type": "light"}]}
GARAGE = {**LOUD, "id": "garage"}
OFF = PIN % "DISARM"


class Black:
    """One controller: ``start`` and ``stop`` are the application's, the files and the pins outlive it."""

    def __init__(self, path, *template: dict) -> None:
        self.path, self.template = path, template
        self.expander = Expander()
        self.entries = {name: self.entry(name) for name in NAMES}

    @staticmethod
    def entry(name: str, **more) -> dict:
        return {"id": name, "kind": "mcp", "mcp_id": "mcp1", "pin": NAMES.index(name), "output_type": "switch",
                "restore_state": True, **more}

    def write(self) -> None:
        (self.path / "config.yaml").write_text(yaml.safe_dump(
            {"boneio": {"name": "b"}, "output": list(self.entries.values()), "template": list(self.template)}), encoding="utf-8")

    async def start(self) -> None:
        self.write()
        loop = asyncio.get_running_loop()
        helper = ConfigHelper(name="b", serial_override="blk0001", config_file_path=str(self.path / "config.yaml"))
        config = helper.get_config()
        self.states = StateManager(str(self.path / "state.json"))
        self.bus = EventBus(loop)
        await self.bus.start()
        messages = LocalMessageBus()
        self.manager = m = SimpleNamespace(
            _config_helper=helper, config_helper=helper, message_bus=messages, _message_bus=messages, _topic_prefix="b",
            event_bus=self.bus, _event_bus=self.bus, state_manager=self.states, _state_manager=self.states,
            inputs=MagicMock(_inputs={}, get_all_inputs=dict), send_message=lambda **_kw: None, loop=loop, _hardware_errors=[])
        m.publish_ha_discovery = lambda **kw: Manager.publish_ha_discovery(m, **kw)
        o = m.outputs = self.outputs = OutputManager.__new__(OutputManager)
        o._manager, o._outputs, o._configured_output_groups, o._outputs_group, o._ha_topics = m, {}, {}, [], set()
        o._interlock_manager = SoftwareInterlockManager()
        o._mcp, o._pcf, o._pca, o.grouped_outputs_by_expander = {"mcp1": self.expander}, {}, {}, {"mcp1": {}}
        o._initialize_outputs(config.get("output") or [])
        template = config.get("template") or []
        m.templates = TemplateManager(m, [e for e in template if e["platform"] != "irrigation"])
        m.irrigation = IrrigationManager(m, [e for e in template if e["platform"] == "irrigation"])
        await Manager._turn_off_leftovers(m)
        await self.calm()

    async def stop(self) -> None:
        await self.calm()
        self.states.cancel_pending_and_save()  # as the application does, before anything is turned off
        await asyncio.gather(self.manager.templates.stop(), self.manager.irrigation.stop())
        await self.calm()
        await self.bus.stop()

    async def power_cut(self) -> None:
        """Nothing is turned off or told, what was saved is there, and the relays fall off."""
        await self.calm()
        await self.states.save_state()
        await self.bus.stop()
        self.expander.pins.clear()
        await self.start()

    async def restart(self) -> None:
        await self.stop()
        await self.start()

    async def save(self) -> None:
        await self.calm()
        self.write()
        self.manager._config_helper.reload_config()
        await self.outputs.reload_outputs()
        await self.calm()

    async def take(self, *names: str) -> None:
        for name in names:
            self.entries.pop(name, None)
        await self.save()

    async def put_back(self, *names: str) -> None:
        for name in names:
            self.entries.setdefault(name, self.entry(name))
        await self.save()

    async def calm(self) -> None:
        """Until every event is delivered and every relay command done."""
        for _ in range(4):
            await asyncio.sleep(0.004)
            await self.bus._event_queue.join()

    def alarm(self, name: str = "alarm"):
        return self.manager.templates.alarm_manager.get(name)

    async def order(self, command: str, name: str = "alarm") -> None:
        await self.alarm(name).handle_command("", command)
        await self.calm()

    def on(self) -> list[str]:
        """The relays that are on, configured or not."""
        return [name for name in NAMES if self.expander.pins.get(NAMES.index(name))]


@pytest.fixture
async def black(tmp_path, monkeypatch):
    monkeypatch.setattr(outputs_module, "DISCOVERY_REMOVAL_PAUSE", 0)
    made: list[Black] = []

    async def make(*template: dict) -> Black:
        made.append(Black(tmp_path, *template))
        await made[-1].start()
        return made[-1]

    yield make
    for one in made:
        await one.stop()


# ── an alarm ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("restart", [None, "while it sounds", "after the disarm"])
@pytest.mark.parametrize("gone", [("siren",), ("lamp",), ("siren", "lamp")])
async def test_what_a_disarmed_alarm_had_on_stays_off_when_it_is_put_back(black, gone, restart):
    one = await black(LOUD)
    await one.order("TRIGGER")
    await one.take(*gone)
    assert one.on() == ["siren", "lamp"]  # it sounds on
    if restart == "while it sounds":
        await one.restart()
        assert one.alarm().state == "triggered"
    await one.order(OFF)
    assert one.on() == []
    if restart == "after the disarm":
        await one.restart()
    await one.put_back(*gone)
    assert one.on() == [] and one.alarm().state == "disarmed"
    await one.restart()
    assert one.on() == []


@pytest.mark.parametrize("before", [True, False], ids=["before its relay is off", "after"])
@pytest.mark.parametrize("which", ["siren", "lamp"])
async def test_an_output_put_back_in_the_moment_of_the_disarm_stays_off(black, before, which):
    one = await black(LOUD)
    await one.order("TRIGGER")
    await one.take("siren", "lamp")
    alarm = one.alarm()
    for output in [o.output for o in alarm._outputs if o.output.id == which]:
        turn_off = output.async_turn_off

        async def slow(turn_off=turn_off, **kwargs):
            if not before:
                await turn_off(**kwargs)
            if len(one.entries) < len(NAMES):
                await one.put_back("siren", "lamp")
            if before:
                await turn_off(**kwargs)

        output.async_turn_off = slow
    await one.order(OFF)
    assert one.on() == []


async def test_a_light_that_was_on_by_hand_stays_on(black):
    """Taken out and put back while the alarm is quiet; nobody turned it off, and nobody should."""
    one = await black(LOUD)
    await one.outputs.get_output("lamp").async_turn_on()
    await one.calm()
    await one.take("lamp")
    await one.order(OFF)
    await one.put_back("lamp")
    assert one.on() == ["lamp"]


async def test_two_alarms_on_a_siren_that_is_gone_do_not_wait_for_each_other(black):
    one = await black(LOUD, GARAGE)
    await one.order("TRIGGER")
    await one.take("siren")
    await one.order("TRIGGER", "garage")
    await one.order(OFF)
    await one.order(OFF, "garage")
    assert one.on() == []


async def test_the_end_of_an_alarm_leaves_the_output_that_got_the_sirens_terminal(black):
    one = await black(LOUD)
    await one.order("TRIGGER")
    one.entries.pop("siren")
    one.entries["porch"] = {**one.entry("siren"), "id": "porch"}
    await one.save()
    await one.outputs.get_output("porch").async_turn_on()
    await one.calm()
    await one.order(OFF)
    assert one.on() == ["siren"]  # its terminal: the porch light
    one.entries.pop("porch")
    await one.save()
    await one.outputs._outputs["lamp"].async_turn_off()
    one.expander.pins[0] = False
    await one.put_back("siren")
    assert one.on() == []


@pytest.mark.parametrize("seed", range(6))
async def test_whatever_the_order_disarmed_means_quiet(black, seed):
    dice = random.Random(seed)
    one = await black(LOUD, GARAGE)
    done: list[str] = []
    for _ in range(14):
        what = dice.choice(["take", "put_back", "TRIGGER", OFF, OFF, "restart", "power_cut"])
        name = dice.choice(["siren", "lamp"])
        alarm = dice.choice(["alarm", "garage"])
        done.append(f"{what} {name if what in ('take', 'put_back') else alarm}")
        if what in ("restart", "power_cut"):
            await getattr(one, what)()
        elif what in ("take", "put_back"):
            await getattr(one, what)(name)
        else:
            await one.order(what, alarm)
        states = {one.alarm(a).state for a in ("alarm", "garage")}
        if states == {"disarmed"}:
            assert one.on() == [], done
        elif "siren" in one.entries:
            assert "siren" in one.on(), done
    for alarm in ("alarm", "garage"):
        await one.order(OFF, alarm)
    assert one.on() == [], done
    await one.put_back("siren", "lamp")
    assert one.on() == [], done
    await one.restart()
    assert one.on() == [], done


# ── the others ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("ends", ["by itself", "with the application"])
async def test_valves_and_a_pump_that_were_open_stay_closed_when_they_are_put_back(black, ends):
    one = await black(GARDEN)
    garden = one.manager.irrigation.controllers["garden"]
    await garden.start_full_cycle()
    await until(lambda: one.on() == ["valve_1", "pump"])
    await one.take("valve_1", "pump")
    assert one.on() == ["valve_1", "pump"]
    await (garden.full_stop() if ends == "by itself" else one.restart())
    await one.calm()
    assert one.on() == []
    await one.put_back("valve_1", "pump")
    assert one.on() == []


@pytest.mark.parametrize("ends", ["by itself", "with the application"])
async def test_a_heater_that_was_on_stays_off_when_it_is_put_back(black, ends):
    one = await black(HEATING)
    heating = one.manager.templates.thermostat_manager.get("heating")
    heating.update_sensor_temperature("t1", 5.0)
    await until(lambda: one.on() == ["heater"])
    await one.take("heater")
    if ends == "by itself":
        heating.update_sensor_temperature("t1", 40.0)
        await until(lambda: one.on() == [])
        await one.calm()
    else:
        one.template = ()
        await one.restart()
    assert one.on() == []
    await one.put_back("heater")
    assert one.on() == []


@pytest.mark.parametrize("ends", ["by itself", "with the application"])
async def test_a_gate_relay_that_was_on_stays_off_when_it_is_put_back(black, ends):
    one = await black({**GATE, "pulse_duration": "150ms" if ends == "by itself" else "10s"})
    gate = one.manager.templates.gate_manager.get("gate")
    await gate.handle_command("", "OPEN")
    await until(lambda: one.on() == ["motor"])
    await one.take("motor")
    if ends == "by itself":
        await until(lambda: one.on() == [])
    else:
        await one.restart()
    await one.calm()
    await one.put_back("motor")
    assert one.on() == []


async def test_a_gate_relay_put_back_during_its_pulse_goes_off_with_it(black):
    """The timer of the pulse has the relay it began with, which has the terminal of the one that is there again."""
    one = await black({**GATE, "pulse_duration": "300ms"})
    await one.manager.templates.gate_manager.get("gate").handle_command("", "OPEN")
    await until(lambda: one.on() == ["motor"])
    await one.take("motor")
    await one.put_back("motor")
    assert one.on() == ["motor"]
    await until(lambda: one.on() == [])


async def test_what_an_alarm_that_is_gone_too_had_on_stays_off(black):
    """A power cut while it sounds; then neither the alarm nor its outputs are in the configuration."""
    one = await black(LOUD)
    await one.order("TRIGGER")
    await one.take("siren", "lamp")
    one.template = ()
    await one.power_cut()
    await one.put_back("siren", "lamp")
    assert one.on() == []


async def test_an_output_nobody_turned_off_keeps_its_state(black):
    one = await black()
    await one.outputs.get_output("motor").async_turn_on()
    await one.calm()
    await one.take("motor")
    await one.restart()
    assert json.loads((one.path / "state.json").read_text())["output"]["motor"] is True
    await one.put_back("motor")
    assert one.on() == ["motor"]


# ── another output on the terminal ───────────────────────────────────────


async def rename(one: Black, name: str) -> None:
    """The way the panel and the API tell people to change an id: remove the entry, add one on its terminal."""
    del one.entries[name]
    one.entries["other"] = {**one.entry(name), "id": "other"}
    await one.save()


@pytest.mark.parametrize("running", [False, True], ids=["before", "while watering"])
async def test_no_valve_stays_open_when_its_terminal_has_another_output(black, running):
    one = await black(GARDEN)
    garden = one.manager.irrigation.controllers["garden"]
    if running:
        await garden.start_full_cycle()
        await until(lambda: one.on() == ["valve_1", "pump"])
    await rename(one, "valve_1")
    if not running:
        await garden.start_full_cycle()
        await one.calm()
    assert "valve_1" not in one.on()
    await garden.full_stop()
    await one.calm()
    assert one.on() == []


@pytest.mark.parametrize("running", [False, True], ids=["before", "while heating"])
async def test_no_heater_stays_on_when_its_terminal_has_another_output(black, running):
    one = await black(HEATING)
    heating = one.manager.templates.thermostat_manager.get("heating")
    if running:
        heating.update_sensor_temperature("t1", 5.0)
        await until(lambda: one.on() == ["heater"])
    await rename(one, "heater")
    heating.update_sensor_temperature("t1", 4.0)
    await one.calm()
    heating.update_sensor_temperature("t1", 40.0)
    await one.calm()
    assert one.on() == []


async def test_no_gate_relay_stays_on_when_its_terminal_has_another_output(black):
    one = await black({**GATE, "pulse_duration": "50ms"})
    await rename(one, "motor")
    await one.manager.templates.gate_manager.get("gate").handle_command("", "OPEN")
    await asyncio.sleep(0.1)
    await one.calm()
    assert one.on() == []


# ── it goes on without its output ────────────────────────────────────────


async def test_a_heater_that_is_put_back_while_it_is_cold_heats(black):
    one = await black(HEATING)
    heating = one.manager.templates.thermostat_manager.get("heating")
    heating.update_sensor_temperature("t1", 5.0)
    await until(lambda: one.on() == ["heater"])
    await one.take("heater")
    heating.update_sensor_temperature("t1", 40.0)
    await until(lambda: one.on() == [])
    heating.update_sensor_temperature("t1", 5.0)
    await until(lambda: one.on() == ["heater"])
    await one.put_back("heater")
    assert one.on() == ["heater"]


@pytest.mark.parametrize("again", ["TRIGGER", "siren"])
async def test_a_light_that_is_gone_is_not_forgotten_over_a_power_cut(black, again):
    one = await black(LOUD)
    await one.order("TRIGGER")
    await one.take("siren", "lamp")
    await (one.order("TRIGGER") if again == "TRIGGER" else one.put_back("siren"))
    await one.power_cut()
    await one.order(OFF)
    await one.put_back("siren", "lamp")
    assert one.on() == []


async def test_what_was_on_at_a_power_cut_stays_off_when_it_is_put_back(black):
    """Neither the watering nor the pulse goes on after it, so nothing would ever turn them off."""
    one = await black(GARDEN, {**GATE, "pulse_duration": "10s"})
    await one.manager.irrigation.controllers["garden"].start_full_cycle()
    await one.manager.templates.gate_manager.get("gate").handle_command("", "OPEN")
    await until(lambda: one.on() == ["motor", "valve_1", "pump"])
    await one.take("motor", "valve_1", "pump")
    await one.power_cut()
    await one.put_back("motor", "valve_1", "pump")
    assert one.on() == []


@pytest.mark.parametrize("cut", ["power_cut", "restart"])
@pytest.mark.parametrize("sources, gone", [(["pump"], "valve_1"), (["pump", "motor"], "motor")], ids=["no zone", "no source"])
async def test_a_pump_whose_irrigation_does_not_come_up_is_turned_off(black, sources, gone, cut):
    one = await black({**GARDEN, "zones": GARDEN["zones"][:1], "water_sources": [{"id": "well", "outputs": sources}]})
    await one.manager.irrigation.controllers["garden"].start_full_cycle()
    await until(lambda: set(one.on()) == {"valve_1", *sources})
    await one.take(gone)
    await getattr(one, cut)()
    await one.calm()
    assert one.on() == []


async def test_no_pump_runs_against_closed_valves_when_the_next_one_is_refused(black):
    one = await black({**GARDEN, "valve_overlap": "1s"})
    garden = one.manager.irrigation.controllers["garden"]
    await garden.start_full_cycle()
    await until(lambda: one.on() == ["valve_1", "pump"])
    await rename(one, "valve_2")
    await garden.next_valve()
    await one.calm()
    assert one.on() == [] and garden.is_idle


async def test_a_thermostat_that_does_not_start_keeps_no_alarm_from_starting(black):
    from boneio.core.manager.manager import Manager

    one = await black(HEATING, LOUD, GATE)
    templates, started = one.manager.templates, []
    for name in ("alarm", "gate"):
        item = templates.alarm_manager.get(name) if name == "alarm" else templates.gate_manager.get(name)
        item.start = AsyncMock(side_effect=lambda name=name: started.append(name))
    templates.thermostat_manager.get("heating").start = AsyncMock(side_effect=OSError("bus"))
    one.manager.irrigation.reconnect = AsyncMock(side_effect=lambda: started.append("irrigation"))
    one.manager._switch_returns_armed = True
    with pytest.raises(OSError):  # whoever called tries again
        await Manager.start_automations(one.manager)
    assert started == ["alarm", "gate", "irrigation"]


async def test_a_siren_put_back_is_silent_when_the_disarm_overtakes_its_slow_relay(black, monkeypatch):
    """Its turning on is still under way as the alarm ends: whatever ends last, it ends off."""
    one = await black(LOUD)
    await one.order("TRIGGER")
    await one.take("siren")
    turn_on, under_way = MCPOutput.turn_on, threading.Event()

    def slowly(self, timestamp=None):
        under_way.set()
        time.sleep(0.15)
        turn_on(self, timestamp)

    monkeypatch.setattr(MCPOutput, "turn_on", slowly)
    one.entries["siren"] = one.entry("siren")
    one.write()
    one.manager._config_helper.reload_config()
    await one.outputs.reload_outputs()
    await until(under_way.is_set)
    await one.order(OFF)  # returns while the relay is still being switched on
    await asyncio.sleep(0.3)
    await one.calm()
    assert one.on() == [] and one.outputs.get_output("siren").state == "OFF"
