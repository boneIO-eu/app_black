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

EVERYTHING = ("supply", "hardware", "inputs", "configuration", "restart", "remote_devices", "modbus", "can", "mqtt",
              "clock", "disk")


@pytest.fixture
def home(broker, tmp_path, monkeypatch):  # noqa: F811
    """The running application, its GPIO lines read; ``ask()`` is what the tool answers."""
    broker.hold(application.OF_OTHERS)
    lines = SimpleNamespace(read=True)
    monkeypatch.setattr("boneio.hardware.gpio.input.manager.GpioManager.reads", lambda self, pin: lines.read)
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
            "the supply is 11.6 V, below 20 V", "output expander 'mcp1' at address 0x20 did not answer",
            "outputs without their expander do not work: 'lamp'", "presses are not read on inputs 'btn', 'door'",
            "its expander is not available", f"schedule 'night': {HIDDEN}",
            "saved changes in mqtt run only after a restart; event 'btn': it moves to P8_10 after a restart "
            "(section event or binary_sensor)", "Zigbee devices 'socket' cannot be reached",
            "Modbus device 'Meter' (id 'meter') does not answer", "CAN: it did not start", "clock is not set", "90 MB free",
        ):
            assert any(words in what for what in said), words
        assert any("in section output or output_group," in problem["do"] for problem in said.values())
        since = next(p["since"] for what, p in said.items() if "Meter" in what)
        assert since < answer["now"] and since[:10] <= answer["now"][:10]
        assert "since" in next(p for what, p in said.items() if "supply" in what)
        assert "hunter2" not in json.dumps(answer)
        manager.canopen = None


async def test_a_lost_broker_and_bridge_are_told(home):
    async for ctl in home():
        ctl.broker.send("zigbee2mqtt/bridge/state", b"offline")
        await until(lambda: ctl.manager.remote_devices.get_device("z2m").reachable is False)
        assert any("'Zigbee' cannot be reached" in p["what"] for p in (await ctl.ask())["problems"])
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


def test_a_long_list_and_a_long_reason_are_cut():
    assert agent._names([str(n) for n in range(20)]).endswith("'7' and 12 more")
    assert len(agent._problem("x" * 5000, "y")["what"]) == 400


@pytest.mark.parametrize(("link", "words"), [
    ("pair_again", "'Garage' does not accept the key any more"), ("offline", "'Garage' cannot be reached"),
])
def test_a_controller_over_its_native_api_is_told_by_its_link(link, words):
    from datetime import UTC, datetime

    garage = SimpleNamespace(name="Garage", reachable=False, link=link, since=datetime.now(UTC))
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


def test_an_empty_answer_says_when_warnings_are_turned_off(device, problems):  # noqa: F811
    root = logging.getLogger()
    level = root.level
    try:
        root.setLevel(logging.ERROR)
        reply = _call(device, _key(device, KeyScope.PROPOSE), "boneio_recent_problems")
        assert "Warnings are turned off" in _text(reply)
        root.setLevel(logging.INFO)
        assert "turned off" not in _text(_call(device, _key(device, KeyScope.PROPOSE), "boneio_recent_problems"))
    finally:
        root.setLevel(level)
