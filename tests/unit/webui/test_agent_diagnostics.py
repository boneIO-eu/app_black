"""What an agent is told is wrong with the controller: enough to help with it, and nothing it may not read."""

from __future__ import annotations

import json
import logging
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from tests.unit.core.messaging import test_publish_own as application
from tests.unit.core.messaging.test_publish_own import SOCKET, broker, running, until  # noqa: F401
from tests.unit.webui.test_mcp import _call, _key, _text
from tests.unit.webui.test_mcp import device  # noqa: F401 - a fixture

from boneio.core.auth.api_keys import KeyScope
from boneio.core.auth.models import Role
from boneio.core.utils import problem_log
from boneio.core.utils.problem_log import ProblemLog
from boneio.exceptions import HIDDEN, ConfigurationException, Reason, reason_of
from boneio.webui.middleware import policy
from boneio.webui.routes import agent_diagnostics as agent
from boneio.webui.routes import config_core

# ── who may ask ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(("scope", "path", "allowed"), [
    (KeyScope.READ, "/api/agent/diagnostics", True),
    (KeyScope.READ, "/api/agent/problems", False),  # when something was pressed or refused says who is home
    (KeyScope.PROPOSE, "/api/agent/problems", True),
    (KeyScope.WRITE, "/api/agent/problems", True),
    (KeyScope.INTEGRATION, "/api/agent/diagnostics", False),
    (KeyScope.CONTROLLER, "/api/agent/diagnostics", False),
    *((scope, path, False) for scope in KeyScope
      for path in ("/api/logs", "/api/diagnostics/bundle", "/api/hardware/errors", "/api/agent/anything")),
])
def test_a_key_asks_within_its_scope_and_never_for_the_log(scope, path, allowed):
    assert policy.key_allows(scope, "GET", path) is allowed


@pytest.mark.parametrize("path", ["/api/agent/diagnostics", "/api/agent/problems"])
def test_a_read_only_account_has_no_more_of_it_than_of_the_diagnostics_page(path):
    assert not policy.role_allows(Role.VIEWER, "GET", path) and policy.role_allows(Role.ADMIN, "GET", path)


# ── what is wrong ────────────────────────────────────────────────────────

EVERYTHING = ("supply", "temperature", "hardware", "inputs", "configuration", "restart", "remote_devices", "modbus", "can",
              "mqtt", "clock", "disk")


@pytest.fixture
def home(broker, tmp_path, monkeypatch):  # noqa: F811
    """The running application, its GPIO lines read; ``ask()`` is what the tool answers."""
    broker.hold(application.OF_OTHERS)
    lines = SimpleNamespace(read=True)
    monkeypatch.setattr("boneio.hardware.gpio.input.manager.GpioManager.is_unread", lambda self, pin: not lines.read)
    monkeypatch.setattr(agent.shutil, "disk_usage", lambda path: SimpleNamespace(free=2 << 30))

    async def start(extra: str = ""):
        monkeypatch.setattr(application, "CONFIG", application.CONFIG + extra)
        async with running(broker, tmp_path, monkeypatch) as ctl:
            manager = ctl.manager
            monkeypatch.setattr(config_core, "_app_state", SimpleNamespace(manager=manager))
            await until(lambda: manager.remote_devices.get_device("z2m").reachable)

            async def ask() -> dict:
                from boneio.webui.routes import mcp

                answer = await mcp._diagnose(None, {})
                return json.loads(json.dumps(answer))

            yield SimpleNamespace(manager=manager, broker=broker, ask=ask, lines=lines, client=ctl.client)
    return start


async def test_a_healthy_controller_is_told_in_few_words(home):
    async for ctl in home():
        ctl.manager.supply_monitor.attach()
        ctl.manager.supply_monitor.observe(23.9)
        ctl.manager.overheat_monitor.attach(60)
        ctl.manager.overheat_monitor.observe(48.5)
        answer = await ctl.ask()
        assert answer["problems"] == []
        assert tuple(answer["parts"]) == EVERYTHING
        assert {part for part, how in answer["parts"].items() if how == "not used"} == {"can", "modbus"}
        assert set(answer["parts"].values()) == {"ok", "not used"} and answer["parts"]["mqtt"] == "ok"
        assert len(json.dumps(answer, ensure_ascii=False)) < 1500


async def test_every_trouble_is_told_with_what_to_do(home, monkeypatch):
    async for ctl in home():
        manager = ctl.manager
        manager.supply_monitor.attach()
        for _ in range(2):
            manager.supply_monitor.observe(11.6)
        manager.overheat_monitor.attach(60)
        manager.overheat_monitor.observe(75)
        manager.overheat_monitor._hot_for = 3600
        manager.overheat_monitor.observe(76.5)
        manager._hardware_errors.append({"type": "expander", "expander_type": "mcp", "id": "mcp1", "address": 0x20,
                                         "error": "[Errno 121] hunter2", "message": "hunter2"})
        manager.outputs._mcp.clear()
        manager.outputs._outputs.clear()
        manager.config_helper.set_restart_required("mqtt")
        result = await manager.reload_config(["output"])
        assert result["status"] == "error"
        manager._reload_reasons["schedule", "schedule"] = reason_of(ValueError("hunter2"), "schedule 'night'")
        manager._reload_reasons["input", "input"] = Reason("event 'btn': it moves to P8_10 after a restart", restart=True)
        ctl.lines.read = False
        coordinator = MagicMock(failing=True, polling_enabled=True, failing_since=time.monotonic() - 3600)
        coordinator.name, coordinator.id, coordinator._modbus.is_suspended = "Meter", "meter", False
        manager.modbus._modbus_coordinators["meter"] = coordinator
        manager.canopen = SimpleNamespace(trouble="it did not start", is_enabled=False)
        ctl.broker.send("zigbee2mqtt/socket/availability", b"offline")
        await until(lambda: manager.remote_devices.get_device("z2m").lost())
        monkeypatch.setattr(agent.shutil, "disk_usage", lambda path: SimpleNamespace(free=90 << 20))
        monkeypatch.setattr(type(manager.sun), "clock_ready", lambda self: False)

        answer = await ctl.ask()
        assert set(answer["parts"].values()) == {"problem", "ok"} and answer["parts"]["mqtt"] == "ok"
        said = {problem["what"]: problem for problem in answer["problems"]}
        assert all(problem["do"] for problem in said.values())
        for words in (
            "the supply is 11.6 V, below 20 V", "overheating for over an hour: 76.5 °C, the limit is 74 °C",
            "output expander 'mcp1' at address 0x20 did not answer",
            "at the start; without it these outputs do not work: 'lamp', 'fan'", "presses are not read on inputs 'btn', 'door'",
            "for want of the outputs or covers that do not work: output group 'both'", f"schedule 'night': {HIDDEN}",
            "saved changes in mqtt run only after a restart; event 'btn': it moves to P8_10 after a restart "
            "(section event or binary_sensor)", "Zigbee devices 'socket' cannot be reached",
            "Modbus device 'Meter' (id 'meter') does not answer", "CAN: it did not start", "clock is not set", "90 MB free",
        ):
            assert any(words in what for what in said), words
        since = next(p["since"] for what, p in said.items() if "Meter" in what)
        assert since < answer["now"] and since[:10] <= answer["now"][:10]
        assert "since" in next(p for what, p in said.items() if "supply" in what)
        assert "since" in next(p for what, p in said.items() if "overheating" in what)
        assert "hunter2" not in json.dumps(answer)
        manager.canopen = None


async def test_a_lost_broker_and_bridge_are_told(home):
    async for ctl in home():
        ctl.broker.send("zigbee2mqtt/bridge/state", b"offline")
        await until(lambda: ctl.manager.remote_devices.get_device("z2m").reachable is False)
        assert any("do nothing: 'Zigbee' (since 20" in p["what"] for p in (await ctl.ask())["problems"])
        ctl.client._connection_established = False
        (mqtt,) = [p["what"] for p in (await ctl.ask())["problems"] if "MQTT" in p["what"]]
        assert "the broker does not answer or refuses" in mqtt
        ctl.client._tls_error = "/etc/hunter2.pem"
        (mqtt,) = [p["what"] for p in (await ctl.ask())["problems"] if "MQTT" in p["what"]]
        assert "TLS" in mqtt and "hunter2" not in mqtt
        ctl.client._tls_error, ctl.client._connection_established = None, True


async def test_a_source_that_fails_is_unknown_and_costs_no_other(home, monkeypatch):
    async for ctl in home():
        monkeypatch.setattr(type(ctl.manager.sun), "clock_ready", MagicMock(side_effect=OSError("hunter2")))
        answer = await ctl.ask()
        assert answer["parts"]["clock"] == "unknown" and answer["parts"]["mqtt"] == "ok"
        assert answer["problems"] == [] and "hunter2" not in json.dumps(answer)


async def test_one_broken_file_is_one_problem(home, monkeypatch):
    async for ctl in home():
        helper = ctl.manager.config_helper
        with monkeypatch.context() as patch:
            broken = MagicMock(side_effect=ConfigurationException("Error loading yaml: config.yaml, line 9", reason="hunter2"))
            patch.setattr(helper, "reload_config", broken)
            await ctl.manager.reload_config(None)
        (problem,) = (await ctl.ask())["problems"]
        assert problem["what"] == "Error loading yaml: config.yaml, line 9"
        assert "output or output_group, cover, event or binary_sensor, modbus_devices" in problem["do"]
        await ctl.manager.reload_config(["output"])
        (problem,) = (await ctl.ask())["problems"]
        assert "not reloaded since" in problem["what"] and "output" not in problem["do"].split(" and save")[0]


async def test_while_it_starts_it_says_so(home):
    async for ctl in home():
        ctl.manager._startup_complete = ctl.manager.remote_devices._initialized = False
        answer = await ctl.ask()
        assert "still starting" in answer["problems"][0]["what"]
        assert answer["parts"]["remote_devices"] == "starting" and answer["parts"]["can"] == "not used"
        ctl.client._connection_established = False
        assert (await ctl.ask())["parts"]["mqtt"] == "starting"
        ctl.client._connection_established = True
        ctl.manager._startup_complete = ctl.manager.remote_devices._initialized = True


async def test_modbus_devices_that_did_not_start_are_told_of_until_their_reload(home):
    bus = "modbus_devices: [{id: meter, model: sdm120, address: 1, bus: main}]\n"
    async for ctl in home(bus):
        answer = await ctl.ask()
        (problem,) = answer["problems"]
        assert answer["parts"]["modbus"] == "problem"
        assert "no bus is configured in the modbus section" in problem["what"]
        assert "in section modbus_devices," in problem["do"]


#: One entry of each kind that a start goes on without, and what is said of it.
BROKEN = """
location: {latitude: 52.4, longitude: 16.9}
remote_outputs:
  - {id: fan, name: Twice, remote_source: mqtt, device_id: blk00000a, output_id: out_03}
remote_inputs:
  - {id: garage_btn, name: Garage, remote_source: mqtt, device_id: blk00000a, input_id: in_04}
  - {id: btn, name: Twice, remote_source: mqtt, device_id: blk00000a, input_id: in_05}
output_group: [{id: both, outputs: [lamp, gone]}]
cover:
  - {id: blind, open_relay: gone, close_relay: down, open_time: 1s, close_time: 1s}
  - {id: awning, open_relay: up, close_relay: gone, open_time: 1s, close_time: 1s}
cover_group: [{id: all, covers: [blind, awning]}]
threshold: [{id: door, sensor_id: t1, above: 5}]
virtual_energy_sensor: [{id: ves, name: Ves, output_id: gone, sensor_type: power, power_usage: 60W}]
sensor: [{id: attic, address: 28-0000098c7df0}]
schedule:
  - {id: night, name: Night, trigger: {type: time, at: '23:00'}, actions: [{action: output, boneio_output: gone}]}
irrigation: [{id: yard, zones: [{id: bed, valve_id: gone, run_duration: 5min}]}]
template:
  - {id: heating, name: Heating, platform: thermostat, sensor_id: t1, output_id: gone}
  - {id: alarm, platform: alarm_control_panel, codes: [{name: me, code: '1234'}], outputs: [{id: gone}],
      zones: [{name: z, inputs: [door], arm_modes: [armed_away]}]}
  - {id: gate, platform: gate_cover, pulse_output: gone}
  - {id: garden, platform: irrigation, zones: [{id: lawn, valve_id: gone, run_duration: 5min}]}
"""
SAID = {
    "remote_outputs": ["remote output 'fan': another output has this id"],
    "remote_inputs": ["remote input 'btn': another input has this id"],
    "output": ["output group 'both': output 'gone' not found"],
    "cover": ["cover 'blind': open relay 'gone' not found", "cover 'awning': close relay 'gone' not found"],
    "cover_group": ["cover group 'all': none of its covers exists: blind, awning"],
    "threshold": ["threshold 'door': an input has this id"],
    "virtual_energy_sensor": ["virtual energy sensor 'ves': output 'gone' not found"],
    "schedule": ["schedule 'night': none of its actions can run"],
    "sensor": ["sensor 'attic': hunter2"],
    "irrigation": ["irrigation 'yard': zone 'bed': valve 'gone' not found; no zone is left"],
    "template": ["thermostat 'heating': output 'gone' not found", "gate cover 'gate': pulse_output 'gone' not found",
                 "alarm panel 'alarm': output 'gone' not found",
                 "irrigation 'garden': zone 'lawn': valve 'gone' not found; no zone is left"],
}


@pytest.fixture
def broken_home(home, monkeypatch):
    """The house of the other tests with an entry of each kind broken; ``sections`` is it as it should be."""
    import yaml

    good = yaml.safe_load(application.CONFIG)
    config = {**good, **yaml.safe_load(BROKEN)}
    monkeypatch.setattr(application, "CONFIG", yaml.safe_dump(config, sort_keys=False))
    monkeypatch.setattr("boneio.hardware.onewire.DallasSensor", MagicMock(side_effect=OSError("hunter2")))
    return good


async def test_what_a_start_goes_on_without_is_named_until_a_reload_brings_it_up(home, broken_home, tmp_path):
    import yaml

    async for ctl in home():
        manager = ctl.manager
        await until(lambda: "remote_inputs" in manager.failed_reloads)
        told = {section: [str(part) for part in why.parts] for section, why in manager.failed_reloads.items()}
        assert told == SAID
        shown = [error["message"] for error in manager.shown_errors]
        assert sorted(message.partition(" (config.yaml")[0] for message in shown) == sorted(
            why for whys in told.values() for why in whys)

        answer = await ctl.ask()
        assert answer["parts"]["configuration"] == "problem"
        said = " ".join(problem["what"] for problem in answer["problems"])
        for section, whys in SAID.items():
            for why in whys:
                # Of an alarm an agent reads its id and no more, and no text of the operating system.
                why = {"template": why.replace("alarm': output 'gone' not", "alarm': an output it names is not"),
                       "sensor": f"sensor 'attic': {HIDDEN}"}.get(section, why)
                assert why in said

        # A reload that finds the same says it once.
        await manager.reload_config([*SAID])
        assert {section: sorted(map(str, why.parts)) for section, why in manager.failed_reloads.items()} == {
            section: sorted(whys) for section, whys in told.items()}

        path = tmp_path / "config" / "config.yaml"
        config = yaml.safe_load(path.read_text())
        kept = {k: v for k, v in config.items() if k not in SAID}
        path.write_text(yaml.safe_dump({**kept, **broken_home}))
        result = await manager.reload_config([*SAID])
        assert result["status"] == "success", result
        assert manager.failed_reloads == {} and manager.shown_errors == []
        assert (await ctl.ask())["parts"]["configuration"] == "ok"


async def test_an_agent_corrects_what_a_start_left_out_entry_by_entry(home, monkeypatch, tmp_path):
    """Each answer of a save says of its section what boneio_diagnose says after it."""
    import yaml

    from boneio.webui.routes import config_entries

    good = yaml.safe_load(application.CONFIG)
    lamp = {"action": "output", "boneio_output": "lamp"}
    good["event"] = [{"id": "btn", "boneio_input": "in_01", "actions": {"single": [lamp, {"acton": "output"}]}},
                     {"id": "btn2", "boneio_input": "in_03"}]
    garden = next(entry for entry in good["template"] if entry["id"] == "garden")
    garden["schedule"] = [{"time": "noon"}, {"time": "18:00"}]
    monkeypatch.setattr(application, "CONFIG", yaml.safe_dump(good, sort_keys=False))
    monkeypatch.setattr(config_core, "_schedule_debounced_cache_rebuild", lambda _file: None)
    config_core._config_cache.update(data=None, stamp=None)

    async for ctl in home():
        manager = ctl.manager
        path = tmp_path / "config" / "config.yaml"
        monkeypatch.setattr(config_core, "_app_state", SimpleNamespace(manager=manager, yaml_config_file=str(path)))

        async def save(section: str, *changes: dict) -> dict:
            return await config_entries.change_entries(section, config_entries.Entries(changes=list(changes)))

        async def said() -> str:
            answer = await ctl.ask()
            assert (answer["parts"]["configuration"] == "ok") is not bool(answer["problems"])
            return " ".join(problem["what"] for problem in answer["problems"])

        told = await said()
        assert "event 'btn', actions.single[1]: the action is left out, it has no 'action'" in told
        assert "irrigation 'garden': schedule 1: its time is not HH:MM" in told and "noon" not in told
        assert {error["type"] for error in manager.shown_errors} == {"config"}

        # Another entry of the section is not changed while the file does not read; it is said which one that is.
        with pytest.raises(config_entries.HTTPException) as err:
            await save("event", {"id": "btn2", "set": {"name": "Second"}})
        for why in err.value.detail["errors"]:
            assert why.startswith("entry 'btn', which you did not change: ") and "single[1]" in why
        # A template that has nothing to do with the watering is saved, and the answer names what still is not right.
        answer = await save("template", {"id": "heating", "set": {"name": "Heat"}})
        assert answer["applied"] is False and "schedule 1" in str(answer["not_applied"])
        # Sent again: nothing to write, and still not all of it runs.
        assert (await save("template", {"id": "heating", "set": {"name": "Heat"}}))["applied"] is False
        assert "schedule 1" in await said()

        answer = await save("event", {"id": "btn", "set": {"actions": {"single": [lamp, {**lamp, "action_output": "off"}]}}})
        assert answer["applied"] is True
        assert "btn" not in await said()
        answer = await save("template", {"id": "garden", "set": {"schedule": [{"time": "06:00"}, {"time": "18:00"}]}})
        assert answer["applied"] is True and await said() == ""
        assert manager.failed_reloads == {} and manager.shown_errors == []


#: Section -> an entry with a part no start reads, one beside it, and what puts the first right.
FAULTY = {
    "schedule": ({"id": "dusk", "name": "Dusk", "trigger": {"type": "time", "at": "20:00"},
                  "actions": [{"action": "output", "boneio_ouput": "fan"}]},
                 "night", {"set": {"actions": [{"action": "output", "boneio_output": "fan"}]}}),
    "cover": ({"id": "dusk", "open_relay": "fan", "close_relay": "lamp", "open_time": "1s", "close_time": "1s",
               "facade_azimuth": "north"}, "blind", {"unset": ["facade_azimuth"]}),
    "remote_inputs": ({"id": "dusk", "name": "Far", "remote_source": "mqtt", "device_id": "blk00000a", "input_id": "in_09",
                       "actions": {"single": [{"action": "output", "boneio_output": "lamp", "delay": "soon"}]}},
                      "garage_btn", {"set": {"actions": {}}}),
}


async def test_an_entry_with_a_part_left_out_is_named_and_put_right_by_entry(home, monkeypatch, tmp_path):
    import yaml

    from boneio.webui.routes import config_entries

    good = yaml.safe_load(application.CONFIG)
    for section, (entry, _, _) in FAULTY.items():
        good[section].append(entry)
    good["output_group"] += [{"id": "two", "outputs": ["lamp"]}, {"id": "two", "outputs": ["fan"]}]
    monkeypatch.setattr(application, "CONFIG", yaml.safe_dump(good, sort_keys=False))
    monkeypatch.setattr(config_core, "_schedule_debounced_cache_rebuild", lambda _file: None)
    config_core._config_cache.update(data=None, stamp=None)

    async for ctl in home():
        path = tmp_path / "config" / "config.yaml"
        monkeypatch.setattr(config_core, "_app_state", SimpleNamespace(manager=ctl.manager, yaml_config_file=str(path)))

        async def save(section: str, change: dict) -> dict:
            return await config_entries.change_entries(section, config_entries.Entries(changes=[change]))

        async def said() -> list[str]:
            return [problem["what"] for problem in (await ctl.ask())["problems"]]

        assert len(await said()) == len(FAULTY) + 1
        for section, (_, beside, right) in FAULTY.items():
            assert [what for what in await said() if what.startswith(f"{section} 'dusk'")], section
            with pytest.raises(config_entries.HTTPException) as err:
                await save(section, {"id": beside, "set": {"name": "New"}})
            assert all(why.startswith("entry 'dusk', which you did not change: ") for why in err.value.detail["errors"])
            assert (await save(section, {"id": "dusk", **right}))["applied"] is True
            assert not [what for what in await said() if what.startswith(f"{section} 'dusk'")], section
            assert (await save(section, {"id": beside, "set": {"name": "New"}}))["applied"] is True
        # Two with one id: neither can be named, and an error about both says which id.
        with pytest.raises(config_entries.HTTPException) as err:
            await save("output_group", {"id": "both", "set": {"name": "New"}})
        assert err.value.detail["errors"] == ["output_group: Output IDs are not unique: two."]
        assert len(await said()) == 1 and "'two'" in (await said())[0]


async def test_a_remote_entry_whose_device_is_not_configured_is_named(home, monkeypatch, tmp_path):
    import yaml

    good = yaml.safe_load(application.CONFIG)
    good["remote_outputs"].append({"id": "far", "name": "Far", "remote_source": "can", "device_id": "gone", "output_id": "7"})
    good["remote_outputs"].append({"id": "roller", "name": "Roller", "remote_source": "mqtt", "device_id": "gone",
                                   "output_id": "c1", "output_type": "cover"})
    good["remote_inputs"].append(
        {"id": "far_btn", "name": "Far", "remote_source": "mqtt", "device_id": "gone", "input_id": "in_01"})
    monkeypatch.setattr(application, "CONFIG", yaml.safe_dump(good, sort_keys=False))
    want = [f"{what}: its device 'gone' is not in remote_devices"
            for what in ("remote output 'far'", "remote output 'roller'", "remote input 'far_btn'")]
    async for ctl in home():
        manager = ctl.manager
        await until(lambda: "remote_inputs" in manager.failed_reloads)
        for _ in range(2):
            assert sorted(error["message"].partition(" (config.yaml")[0] for error in manager.shown_errors) == sorted(want)
            said = " ".join(problem["what"] for problem in (await ctl.ask())["problems"])
            assert all(what in said for what in want)
            await manager.reload_config(["remote_devices"])

        path = tmp_path / "config" / "config.yaml"
        config = yaml.safe_load(path.read_text())
        config["remote_devices"].append({"id": "gone", "name": "Back", "protocol": "mqtt"})
        config["remote_outputs"][-2]["remote_source"] = "mqtt"
        path.write_text(yaml.safe_dump(config))
        assert (await manager.reload_config(["remote_devices"]))["status"] == "success"
        assert manager.failed_reloads == {}

        # A controller heard on the CAN bus is in no configuration; without a bus there is none to hear.
        entry = {"device_id": "can_5"}
        assert manager.lacks_device(entry)
        monkeypatch.setitem(manager.config_helper.get_config(), "can", {"node_id": 1})
        assert manager.lacks_device(entry) is None and manager.lacks_device({"device_id": "gone2"})


async def test_a_quick_action_that_puts_a_left_out_action_right_takes_the_notice_away(home, monkeypatch, tmp_path):
    import yaml

    from boneio.webui.routes import config_actions

    lamp = {"action": "output", "boneio_output": "lamp"}
    good = yaml.safe_load(application.CONFIG)
    good["event"] = [{"id": "btn", "boneio_input": "in_01", "actions": {"single": [{"acton": "output"}], "double": [lamp]}},
                     {"id": "btn2", "boneio_input": "in_03", "actions": {"single": [{"acton": "output"}]}}]
    monkeypatch.setattr(application, "CONFIG", yaml.safe_dump(good, sort_keys=False))
    async for ctl in home():
        manager = ctl.manager
        path = tmp_path / "config" / "config.yaml"
        state = SimpleNamespace(manager=manager, yaml_config_file=str(path), websocket_manager=None)
        for module in (config_core, config_actions):
            monkeypatch.setattr(module, "_app_state", state, raising=False)
        monkeypatch.setattr(config_actions, "_get_app_state", lambda: state)

        def named() -> list[str]:
            return [error["id"] for error in manager.shown_errors]

        assert named() == ["btn", "btn2"]
        fixed = {"click_type": "single", "index": 0, "action_def": lamp}
        assert (await config_actions.update_quick_action({"entity_id": "btn", **fixed}))["applied"] is True
        assert named() == ["btn2"] and list(manager.failed_reloads) == ["input"]
        await config_actions.delete_quick_action({"entity_id": "btn2", "click_type": "single", "index": 0})
        assert named() == [] and manager.failed_reloads == {}


@pytest.fixture
def panel(home, monkeypatch, tmp_path):
    """The routes the panel calls, over the running application; the inputs are in a file of their own."""
    import yaml
    from fastapi import FastAPI
    from starlette.testclient import httpx  # whichever of its names is installed

    from boneio.webui.routes import config_actions, system  # noqa: F401 - the first adds its routes

    async def start(event: list[dict]):
        good = yaml.safe_load(application.CONFIG)
        del good["event"]
        config = tmp_path / "config" / "config.yaml"
        config.parent.mkdir()
        events = config.with_name("event.yaml")
        events.write_text(yaml.safe_dump(event), encoding="utf-8")
        monkeypatch.setattr(application, "CONFIG", yaml.safe_dump(good, sort_keys=False) + "event: !include event.yaml\n")
        monkeypatch.setattr(config_core, "_schedule_debounced_cache_rebuild", lambda _file: None)
        config_core._config_cache.update(data=None, stamp=None)
        async for ctl in home():
            state = SimpleNamespace(manager=ctl.manager, yaml_config_file=str(config), websocket_manager=None)
            for module in (config_core, system):
                monkeypatch.setattr(module, "_app_state", state)
            app = FastAPI()
            app.include_router(config_core.router)
            app.include_router(system.router)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://black") as client:

                async def named() -> list[str]:
                    said = [error["message"] for error in (await client.get("/api/hardware/errors")).json()["errors"]]
                    return sorted(name for name in ("btn", "btn2") for text in said if f"'{name}'" in text)

                async def quick(method: str, name: str, **body) -> dict:
                    answer = await client.request(method, "/api/config/quick-action", json={
                        "entity_id": name, "click_type": "single", "index": 0, **body})
                    assert answer.status_code == 200, answer.text
                    return answer.json()

                yield SimpleNamespace(
                    manager=ctl.manager, client=client, named=named, quick=quick,
                    write=lambda entries: events.write_text(yaml.safe_dump(entries), encoding="utf-8"))
    return start


LAMP = {"action": "output", "boneio_output": "lamp"}


def _button(name: str, terminal: str, *actions: dict) -> dict:
    return {"id": name, "boneio_input": terminal, "actions": {"single": list(actions)}}


@pytest.mark.parametrize("how", ["DELETE", "PUT"])
@pytest.mark.parametrize("since", ["a failed reload", "the start"])
async def test_a_quick_action_that_puts_the_file_right_is_all_it_takes(panel, since, how):
    """What a failed reload did not apply is applied then, also what else was written into the file."""
    wrong = [_button("btn", "in_01", {"acton": "output"}, LAMP), _button("btn2", "in_03", LAMP, LAMP)]
    async for ctl in panel(wrong if since == "the start" else [_button("btn", "in_01", LAMP), _button("btn2", "in_03", LAMP)]):
        if since == "a failed reload":
            ctl.write(wrong)
            assert (await ctl.client.post("/api/config/reload", json=["event"])).status_code == 500
        assert await ctl.named() == ["btn"]

        answer = await ctl.quick(how, "btn", **({"action_def": {**LAMP, "action_output": "off"}} if how == "PUT" else {}))

        assert answer["applied"] is True and await ctl.named() == [] and ctl.manager.failed_reloads == {}
        for name, count in (("btn", 1 if how == "DELETE" else 2), ("btn2", 2)):
            assert len(ctl.manager.inputs.get_input(name)._actions["single"]) == count, name


async def test_a_quick_action_beside_another_wrong_entry_names_that_one(panel):
    async for ctl in panel([_button("btn", "in_01", LAMP), _button("btn2", "in_03", LAMP)]):
        ctl.write([_button("btn", "in_01", {"acton": "output"}), _button("btn2", "in_03", {"acton": "output"})])
        assert (await ctl.client.post("/api/config/reload", json=["event"])).status_code == 500
        assert await ctl.named() == ["btn", "btn2"]

        answer = await ctl.quick("DELETE", "btn")
        assert answer["applied"] is False and "'btn2'" in str(answer["not_applied"]) and "'btn'" not in str(answer["not_applied"])
        assert await ctl.named() == ["btn2"]
        assert (await ctl.quick("DELETE", "btn2"))["applied"] is True and await ctl.named() == []


async def test_one_reason_of_a_section_is_told_once(home, monkeypatch, tmp_path):
    import yaml

    good = yaml.safe_load(application.CONFIG)
    next(entry for entry in good["template"] if entry["id"] == "garden")["area"] = 5
    monkeypatch.setattr(application, "CONFIG", yaml.safe_dump(good, sort_keys=False))
    async for ctl in home():
        # The irrigation in it is looked at by two reloads.
        for section in ("irrigation", "template", "irrigation"):
            assert [error["id"] for error in ctl.manager.shown_errors] == ["garden"]
            (failed,) = (await ctl.manager.reload_config([section]))["failed_sections"]
            assert failed["section"] == "template" and failed["error"].count("'garden'") == 1


async def test_usage_history_is_reloaded_as_a_start_reads_it(home, tmp_path):
    """What does not read collects nothing, and is told."""
    async for ctl in home():
        manager = ctl.manager
        path = tmp_path / "config" / "config.yaml"
        text = path.read_text()
        assert manager.usage_history.enabled
        path.write_text(text + "usage_history: {enabled: maybe, days: 7}\n")
        await manager.reload_config(["usage_history"])
        assert not manager.usage_history.enabled and manager.usage_history.days == 7
        assert [error["kind"] for error in manager.shown_errors] == ["off"]
        path.write_text(text)
        assert (await manager.reload_config(["usage_history"]))["status"] == "success"
        assert manager.usage_history.enabled and manager.usage_history.days == 30 and manager.shown_errors == []


async def test_an_output_of_an_alarm_removed_while_it_sounds_and_put_back(home, monkeypatch, tmp_path):
    """Removed by one call, another template saved by the next: the alarm sounds on, and the siren joins it again."""
    import yaml

    from boneio.webui.routes import config_entries

    good = yaml.safe_load(application.CONFIG)
    siren = {"id": "siren", "boneio_output": "out_07", "output_type": "switch"}
    good["output"].append(siren)
    entry = next(entry for entry in good["template"] if entry["id"] == "alarm")
    entry["outputs"] = [{"id": "siren"}, {"id": "valve1", "type": "light"}]
    monkeypatch.setattr(application, "CONFIG", yaml.safe_dump(good, sort_keys=False))
    monkeypatch.setattr(config_core, "_schedule_debounced_cache_rebuild", lambda _file: None)
    config_core._config_cache.update(data=None, stamp=None)
    async for ctl in home():
        manager = ctl.manager
        path = tmp_path / "config" / "config.yaml"
        monkeypatch.setattr(config_core, "_app_state", SimpleNamespace(manager=manager, yaml_config_file=str(path)))

        async def save(section: str, change: dict) -> dict:
            return await config_entries.change_entries(section, config_entries.Entries(changes=[change]))

        alarm = manager.templates.alarm_manager.get("alarm")
        await alarm.handle_command("", "TRIGGER")
        await until(lambda: manager.outputs.get_output("siren").state == "ON")

        answer = await save("output", {"id": "siren", "remove": True})
        assert answer["applied"] is False and [e["section"] for e in answer["not_applied"]] == ["template"]
        assert "alarm panel 'alarm'" in str(answer["not_applied"])
        await save("template", {"id": "heating", "set": {"name": "Heat"}})
        assert manager.templates.alarm_manager.get("alarm") is alarm and alarm.state == "triggered"
        assert [str(why) for why in manager.failed_reloads["template"].parts] == ["alarm panel 'alarm': output 'siren' not found"]
        assert "alarm panel 'alarm'" in " ".join(problem["what"] for problem in (await ctl.ask())["problems"])

        assert (await save("output", {"add": siren}))["applied"] is True
        assert manager.failed_reloads == {} and alarm.state == "triggered"
        await until(lambda: manager.outputs.get_output("siren").state == "ON")
        await alarm.handle_command("", '{"action": "DISARM", "code": "1234"}')
        # Turning it on as it came back may still be under way; it is turned off right after.
        await until(lambda: manager.outputs.get_output("siren").state == "OFF")


async def test_a_dead_expander_is_one_cause_and_what_follows_from_it(home, monkeypatch):
    from boneio.core.manager import outputs

    monkeypatch.setitem(outputs._EXPANDER_CLASS, "mcp", MagicMock(side_effect=OSError(121, "hunter2")))
    monkeypatch.setattr(application, "CONFIG", application.CONFIG + """
cover:
  - {id: blind, open_relay: up, close_relay: down, open_time: 1s, close_time: 1s}
  - {id: awning, open_relay: up, close_relay: down, open_time: 1s, close_time: 1s}
cover_group: [{id: all, covers: [blind, awning]}]
""")
    async for ctl in home():
        answer = await ctl.ask()
        hardware, follows = answer["problems"]
        assert hardware["what"].startswith("output expander 'mcp_left' at address 0x")
        assert "without it these outputs do not work: 'lamp', 'fan', 'up', 'down', 'valve1'" in hardware["what"]
        for name in ("cover 'blind'", "cover group 'all'", "thermostat 'heating'", "output group 'both'"):
            assert name in follows["what"]
        assert "Change nothing in these entries" in follows["do"]


async def test_a_fault_of_its_own_is_named_beside_a_dead_expander_and_nothing_twice(home, monkeypatch):
    from boneio.core.manager import outputs

    monkeypatch.setitem(outputs._EXPANDER_CLASS, "mcp", MagicMock(side_effect=OSError(121, "hunter2")))
    many = "".join(f"  - {{id: c{n}, open_relay: up, close_relay: down, open_time: 1s, close_time: 1s}}\n" for n in range(12))
    faults = "".join(f"  - {{id: w{n}, open_relay: gone{n}, close_relay: down, open_time: 1s, close_time: 1s}}\n" for n in range(12))
    monkeypatch.setattr(application, "CONFIG", application.CONFIG + f"""
cover:
{many}{faults}
cover_group: [{{id: all, covers: [c1, c2]}}, {{id: typo, covers: [c33, c34]}}]
template:
  - {{id: heating, platform: thermostat, sensor_id: t1, output_id: both}}
""")
    async for ctl in home():
        _, follows, *rest = [problem["what"] for problem in (await ctl.ask())["problems"]]
        assert follows.endswith(" more") and "w1" not in follows and "typo" not in follows
        groups, covers = rest
        # Every one of them, whole: each has to be corrected.
        assert all(f"cover 'w{n}': open relay 'gone{n}' not found" in covers for n in range(12))
        assert groups == "cover group 'typo': none of its covers exists: c33, c34"

        await ctl.manager.reload_config(["output"])
        shown = [error for error in ctl.manager.shown_errors if "'lamp'" in error["message"]]
        assert [error["type"] for error in shown if "group" not in error["message"] and "energy" not in error["message"]] == ["output"]
        assert "its expander is not available" in ctl.manager.failed_reloads["output"]  # the save is told all the same


DEAD = """
output_group: [{id: both, outputs: [lamp, fan]}, {id: mixed, outputs: [lamp, gone]}]
cover:
  - {id: blind, open_relay: up, close_relay: down, open_time: 1s, close_time: 1s}
  - {open_relay: down, close_relay: up, open_time: 1s, close_time: 1s}
  - {id: half, open_relay: up, close_relay: gone, open_time: 1s, close_time: 1s}
cover_group: [{id: nameless, covers: [blind, cover_down_up]}]
template:
  - {id: gate, platform: gate_cover, control_mode: separate, open_output: up, close_output: gone}
schedule:
  - {id: down, name: down, trigger: {type: time, at: '20:00'}, actions: [{action: cover, boneio_cover: blind}, {action: output, boneio_output: both}]}
  - {id: noname, name: noname, trigger: {type: time, at: '20:00'}, actions: [{action: cover, boneio_cover: cover_down_up}]}
  - {id: typo, name: typo, trigger: {type: time, at: '20:00'}, actions: [{action: cover, boneio_cover: blnd}]}
"""


async def test_what_only_follows_is_told_apart_from_what_is_mistyped(home, monkeypatch):
    from boneio.core.manager import outputs

    monkeypatch.setitem(outputs._EXPANDER_CLASS, "mcp", MagicMock(side_effect=OSError(121, "hunter2")))
    monkeypatch.setattr(agent, "_listed", lambda known, most=8, between=", ": between.join(known))
    monkeypatch.setattr(application, "CONFIG", application.CONFIG + DEAD)
    async for ctl in home():
        _, follows, *faults = [problem["what"] for problem in (await ctl.ask())["problems"]]
        follows, faults = follows + ";", "; ".join(faults) + ";"
        for why in ("cover 'blind': open relay 'up' not found; close relay 'down' not found;", "cover group 'nameless': ",
                    "schedule 'down': ", "schedule 'noname': "):
            assert why in follows and why not in faults, why
        for why in ("cover 'half': open relay 'up' not found; close relay 'gone' not found;",
                    "gate cover 'gate': open_output 'up' not found; close_output 'gone' not found;",
                    "output group 'mixed': output 'gone' not found;", "schedule 'typo': "):
            assert why in faults and why not in follows, why


async def test_what_needs_a_cover_that_is_down_is_right_without_a_dead_expander_too(home, monkeypatch):
    monkeypatch.setattr(application, "CONFIG", application.CONFIG + """
cover: [{id: blind, open_relay: gone, close_relay: down, open_time: 1s, close_time: 1s}]
schedule:
  - {id: down, name: down, trigger: {type: time, at: '20:00'}, actions: [{action: cover, boneio_cover: blind}]}
""")
    async for ctl in home():
        follows, fault = (await ctl.ask())["problems"]
        assert "schedule 'down'" in follows["what"] and "Change nothing" in follows["do"]
        assert fault["what"] == "cover 'blind': open relay 'gone' not found"


def test_one_long_name_is_cut_and_not_the_list():
    long = "x" * 300
    assert agent._names([long, "lamp"]) == f"'{'x' * 63}…', 'lamp'"
    told = agent._problem(f"cover '{long}': open relay '{long}' not found; cover 'b': no", "y")["what"]
    assert told == f"cover '{'x' * 63}…': open relay '{'x' * 63}…' not found; cover 'b': no"


def test_a_long_list_ends_with_how_many_more_there_are():
    assert agent._names([str(n) for n in range(20)]).endswith("'7' and 12 more")


@pytest.mark.parametrize(("link", "words"), [
    ("pair_again", "'Garage' does not accept the key any more"),
    ("offline", "remote devices cannot be reached, their outputs and inputs do nothing: 'Garage'"),
])
def test_a_controller_over_its_native_api_is_told_by_its_link(link, words):
    from datetime import UTC, datetime

    garage = SimpleNamespace(name="Garage", reachable=False, link=link, lost_at=None, since=datetime.now(UTC))
    manager = SimpleNamespace(remote_devices=SimpleNamespace(_initialized=True, get_all_devices=lambda: {"g": garage}))
    (problem,) = agent._remote_devices(manager)
    assert words in problem["what"]


def test_nobody_is_said_to_be_offline_before_it_was_tried():
    device_ = SimpleNamespace(name="Lamp", reachable=None)
    manager = SimpleNamespace(remote_devices=SimpleNamespace(_initialized=True, get_all_devices=lambda: {"l": device_}))
    assert agent._remote_devices(manager) == []


def test_whether_a_device_is_reached_is_not_known_before_it_is_tried():
    from boneio.core.remote.esphome import ESPHomeRemoteDevice
    from boneio.core.remote.wled import WLEDRemoteDevice

    for kind, tried, up in ((ESPHomeRemoteDevice, "_reconnect_logic", "_connected"),
                            (WLEDRemoteDevice, "_ws_task", "_ws_connected")):
        device_ = kind.__new__(kind)
        setattr(device_, tried, None)
        setattr(device_, up, False)
        assert device_.reachable is None
        setattr(device_, tried, object())
        assert device_.reachable is False
        setattr(device_, up, True)
        assert device_.reachable is True


def test_since_when_a_device_is_not_reached():
    from boneio.core.remote.can import CANInputDevice

    device_ = CANInputDevice("inputs", "Inputs", 1)
    assert device_.lost_at is None
    device_.set_online(False)
    first = device_.lost_at
    device_.set_online(False)
    assert first is not None and device_.lost_at == first
    device_.set_online(True)
    assert device_.lost_at is None


def test_what_is_wrong_with_the_can_bus():
    from boneio.core.manager.canopen import CANopenManager

    can = CANopenManager(None, {"enabled": True})
    can.__class__ = type("Can", (CANopenManager,), {"is_enabled": True})
    assert can.trouble == "it did not start"
    can._running = True
    assert can.trouble is None
    can._bus_off_restarts = 2
    assert "bus-off" in can.trouble
    can._bus_off_restarts, can._receive_lost = 0, True
    assert "went down" in can.trouble
    can._receive_lost = False
    can._on_other_lss_master()
    assert "another CAN master" in can.trouble


# ── the warnings and errors ──────────────────────────────────────────────


@pytest.fixture
def problems(monkeypatch):
    kept = ProblemLog()
    monkeypatch.setattr(agent, "PROBLEMS", kept)
    logger = logging.getLogger("boneio.test_agent")
    logger.addHandler(kept)
    yield logger
    logger.removeHandler(kept)


@pytest.mark.parametrize("as_service", [True, False])
def test_an_agent_reads_what_was_logged_without_its_values(device, problems, monkeypatch, as_service):  # noqa: F811
    monkeypatch.setattr("boneio.webui.services.logs.is_running_as_service", lambda: as_service)
    problems.setLevel(logging.INFO)
    problems.info("%s pressed in the bedroom", "IN_02")
    for name in ("IN_02", "IN_03"):
        problems.warning("Long press on %s exceeded %ss", name, 30)
    problems.error(f"Login with {'hunter2'} refused")
    reply = _call(device, _key(device, KeyScope.PROPOSE), "boneio_recent_problems")
    answer = json.loads(_text(reply))
    refused, long = answer["lines"]
    assert long["message"] == "Long press on … exceeded …s" and long["count"] == 2
    assert refused["message"] is None and refused["level"] == "error" and refused["module"] == "boneio.test_agent"
    assert answer["kept_since"] and "Diagnostics > Device log" in answer["note"]
    for never in ("hunter2", "IN_0", "bedroom"):
        assert never not in _text(reply)


def test_the_number_and_the_time_asked_for_are_kept_to(device, problems, monkeypatch):  # noqa: F811
    token = _key(device, KeyScope.PROPOSE)
    problems.warning("one")
    problems.warning("two")
    answer = json.loads(_text(_call(device, token, "boneio_recent_problems", limit=1)))
    assert [line["message"] for line in answer["lines"]] == ["two"] and answer["older_not_shown"] == 1
    now = time.monotonic()
    monkeypatch.setattr(problem_log.time, "monotonic", lambda: now + 2 * 3600)
    assert json.loads(_text(_call(device, token, "boneio_recent_problems", hours=1)))["lines"] == []
    assert len(json.loads(_text(_call(device, token, "boneio_recent_problems", hours=3)))["lines"]) == 2
    for wrong in ({"hours": 0}, {"hours": 169}, {"limit": 101}, {"limit": "5"}, {"limit": True}):
        reply = _call(device, token, "boneio_recent_problems", **wrong)
        assert reply["result"]["isError"] is True and "whole number" in _text(reply)


@pytest.mark.parametrize("name", [None, "boneio"])
def test_an_empty_answer_says_when_warnings_are_turned_off(device, problems, name):  # noqa: F811
    root = logging.getLogger(name)
    level = root.level
    try:
        root.setLevel(logging.ERROR)
        reply = _call(device, _key(device, KeyScope.PROPOSE), "boneio_recent_problems")
        assert "Warnings are turned off" in _text(reply)
        root.setLevel(logging.INFO)
        assert "turned off" not in _text(_call(device, _key(device, KeyScope.PROPOSE), "boneio_recent_problems"))
    finally:
        root.setLevel(level)


async def test_what_a_start_left_out_of_an_entry_is_told_once_until_it_is_put_right(home, monkeypatch, tmp_path):
    """In the panel, to an agent and by every reload the same, in one mechanism with what did not come up."""
    import yaml

    good = yaml.safe_load(application.CONFIG)
    faulty = {
        "event": [{"id": "btn", "boneio_input": "in_01", "actions": {"single": [
            {"action": "output", "boneio_output": "fan", "delay": "-5s"}, {"action": "output", "boneio_ouput": "fan"}]}}],
        "schedule": [{**good["schedule"][0], "actions": [{"action": "output"}]}],
    }
    monkeypatch.setattr(application, "CONFIG", yaml.safe_dump({**good, **faulty}, sort_keys=False))
    async for ctl in home():
        manager = ctl.manager
        kinds = [("action", "event"), ("delay", "event"), ("action", "schedule")]
        for _ in range(2):
            assert sorted((e["kind"], e["section"]) for e in manager.shown_errors) == sorted(kinds)
            said = " ".join(problem["what"] for problem in (await ctl.ask())["problems"])
            for place in ("event 'btn', actions.single[1]: ", "event 'btn', actions.single[0].delay: ", "schedule 'night', actions[0]: "):
                assert said.count(place) == 1
            result = await manager.reload_config(["event", "schedule", "remote_devices"])
            assert {f["section"] for f in result["failed_sections"]} >= {"event", "schedule"}

        path = tmp_path / "config" / "config.yaml"
        path.write_text(yaml.safe_dump({**yaml.safe_load(path.read_text()), "event": good["event"], "schedule": good["schedule"]}))
        assert (await manager.reload_config(["event", "schedule"]))["status"] == "success"
        assert manager.shown_errors == [] and (await ctl.ask())["parts"]["configuration"] == "ok"
