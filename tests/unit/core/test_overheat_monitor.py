"""OverheatMonitor: an hour above 74 °C raises the alarm, 72 °C ends it, and only the board's sensor feeds it."""

import asyncio
import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from boneio.core.config.config_helper import ConfigHelper
from boneio.core.manager import controller_alarm, overheat_monitor
from boneio.core.manager.overheat_monitor import OverheatMonitor


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(at=1000.0)
    time = SimpleNamespace(monotonic=lambda: now.at)
    monkeypatch.setattr(overheat_monitor, "time", time)
    monkeypatch.setattr(controller_alarm, "time", time)
    return now


@pytest.fixture
def home(clock):
    sent, told = [], []
    manager = SimpleNamespace(
        _hardware_errors=[{"type": "expander", "id": "mcp1"}],
        _topic_prefix="boneio/test",
        _config_helper=MagicMock(topic_prefix="boneio/test"),
        send_message=lambda topic, payload, retain: sent.append((topic, payload and json.loads(payload))),
        publish_ha_discovery=MagicMock(),
        alarms_changed=lambda: told.append(1),
    )
    monitor = OverheatMonitor(manager)
    monitor.attach(60)

    def read(celsius, *, minutes=0.0, every=1.0):
        """``minutes`` of readings, one ``every`` so many; one reading now without ``minutes``."""
        monitor.observe(celsius)
        for _ in range(round(minutes / every)):
            clock.at += every * 60
            monitor.observe(celsius)

    def states():
        return [payload["state"] for topic, payload in sent if topic == "boneio/test/overheat/state"]

    return SimpleNamespace(monitor=monitor, manager=manager, sent=sent, told=told, read=read, clock=clock, states=states)


def _errors(home):
    return [e for e in home.manager._hardware_errors if e["type"] == "temperature"]


def test_it_rises_at_the_first_reading_an_hour_after_the_first_hot_one(home, caplog):
    home.read(75.0, minutes=59)
    assert not home.monitor.raised and home.sent == [] and home.told == []
    home.clock.at += 60
    home.read(76.125)
    assert home.monitor.raised and home.states() == ["ON"] and home.told == [1]
    assert _errors(home)[0]["temperature"] == 76.1 and _errors(home)[0]["threshold"] == 74.0
    assert home.manager._hardware_errors[0]["type"] == "expander"
    assert any(r.levelname == "WARNING" and "76.1" in r.getMessage() for r in caplog.records)
    attributes = [p for t, p in home.sent if t.endswith("/attributes")][-1]
    assert attributes["temperature"] == 76.1 and attributes["threshold"] == 74.0
    assert datetime.fromisoformat(attributes["since"]).tzinfo is not None


def test_exactly_74_is_not_above(home):
    home.read(74.0, minutes=180)
    assert not home.monitor.raised


def test_only_time_above_74_counts_and_74_starts_the_hour_again(home):
    home.read(74.125)
    home.read(73.0, minutes=120)
    assert not home.monitor.raised
    home.read(75.0, minutes=59)
    home.read(74.0)
    home.read(75.0, minutes=59)
    assert not home.monitor.raised
    home.read(75.0, minutes=1)
    assert home.monitor.raised


def test_it_ends_at_72_and_needs_an_hour_to_come_back(home):
    home.read(75.0, minutes=60)
    home.read(72.1)
    assert home.monitor.raised
    home.read(72.0)
    assert not home.monitor.raised and _errors(home) == [] and home.states() == ["ON", "OFF"]
    assert [p for t, p in home.sent if t.endswith("/attributes")][-1]["since"] is None
    home.read(80.0, minutes=59)
    assert not home.monitor.raised


def test_an_hour_without_readings_is_not_an_hour_of_heat(home):
    home.read(75.0)
    home.clock.at += 3600
    home.read(75.0)
    assert not home.monitor.raised
    home.read(75.0, minutes=60)
    assert home.monitor.raised


def test_a_missed_reading_or_two_change_nothing(home):
    home.read(75.0, minutes=60, every=5)
    assert home.monitor.raised


def test_what_was_not_read_is_left_out_and_restarts_nothing(home):
    home.read(75.0, minutes=30)
    home.clock.at += 1800
    home.read(75.0, minutes=29)
    assert not home.monitor.raised
    home.read(75.0, minutes=1)
    assert home.monitor.raised


def test_a_sensor_read_every_half_an_hour_raises_it_as_well(home):
    home.monitor.attach(1800)
    home.read(75.0, minutes=30, every=30)
    assert not home.monitor.raised
    home.read(75.0, minutes=30, every=30)
    assert home.monitor.raised


def test_what_is_said_holds_while_it_cools_down_as_well(home):
    home.read(75.0, minutes=60)
    home.read(73.0)
    assert home.monitor.raised
    assert "73.0 °C, the limit is 74 °C" in _errors(home)[0]["message"] and "limit 74 °C" in home.monitor.describe()
    assert home.monitor.display_lines()[1] == "73.0 °C, ends at 72 °C"


@pytest.mark.parametrize("minutes", [5, 7, 45])
def test_a_sensor_whose_every_second_reading_fails_raises_it(home, minutes):
    home.monitor.attach(minutes * 60)
    home.read(80.0, minutes=60 + 2 * minutes, every=2 * minutes)
    assert home.monitor.raised


def test_a_new_value_is_told_while_it_stands_and_the_state_is_not_repeated(home):
    home.read(75.0, minutes=60)
    home.read(75.02)
    assert home.told == [1]
    home.read(78.0)
    assert home.told == [1, 1] and _errors(home)[0]["temperature"] == 78.0 and len(_errors(home)) == 1
    assert home.states() == ["ON"]


async def test_home_assistant_gets_a_diagnostic_problem_sensor(home):
    await home.monitor.send_ha_autodiscovery()
    call = home.manager.publish_ha_discovery.call_args.kwargs
    assert call["id"] == "overheat_alert" and call["ha_type"] == "binary_sensor"
    payload = call["payload"]
    assert payload["device_class"] == "problem" and payload["entity_category"] == "diagnostic"
    assert payload["state_topic"] == "boneio/test/overheat/state"
    assert payload["json_attributes_topic"] == "boneio/test/overheat/attributes"
    assert home.states() == ["OFF"]


async def test_without_the_sensor_an_alarm_left_on_the_broker_is_cleared(home):
    home.monitor.attached = False
    await home.monitor.send_ha_autodiscovery()
    home.manager.publish_ha_discovery.assert_not_called()
    assert home.sent == [("boneio/test/overheat/state", None), ("boneio/test/overheat/attributes", None)]
    assert home.monitor.describe() == "not measured (no board temperature sensor)"


LM75, MCP = ("lm75", 0x48), ("mcp9808", 0x18)


def _fed_by(home, monkeypatch, *configured, version="1.1", broken=()):
    """Which of the configured sensors feeds the monitor, by section and address; None when none does."""
    from boneio.core.manager.sensors import SensorManager
    from boneio.core.utils import TimePeriod
    from boneio.hardware.sensor.temperature.mcp9808 import MCP9808
    from boneio.hardware.sensor.temperature.pct2075 import PCT2075

    for section, sensor in (("lm75", PCT2075), ("mcp9808", MCP9808)):
        fault = OSError(121, "Remote I/O error") if section in broken else None
        monkeypatch.setattr(sensor, "SensorClass", MagicMock(__name__=section, side_effect=fault))
    manager = MagicMock(_config_helper=ConfigHelper(name="x", version=version), _hardware_errors=[])
    manager.append_task = lambda coro, name, **_: None
    manager.overheat_monitor = monitor = OverheatMonitor(manager)
    sensors = object.__new__(SensorManager)
    sensors._manager, sensors._temp_sensors = manager, []
    sections = {"lm75": [], "mcp9808": []}
    for section, address in configured:
        sections[section].append(
            {"id": f"{section} {address}", "address": address, "update_interval": TimePeriod(minutes=20)}
        )
    sensors._configure_temp_sensors(sections)
    fed = [sensor for sensor in sensors._temp_sensors if sensor._on_temperature is not None]
    assert monitor.attached == bool(fed) and len(fed) <= 1
    if not fed:
        return None
    assert fed[0]._on_temperature == monitor.observe and monitor.sensor_id == fed[0].id
    assert monitor._max_gap == 3000
    return next((section, address) for section, address in configured if f"{section}{address}" == fed[0].id)


@pytest.mark.parametrize(("version", "own"), [("0.2", MCP), ("0.3", MCP), ("0.4", LM75), ("0.8", LM75), ("1.1", LM75)])
async def test_only_the_sensor_a_controller_of_that_version_has_feeds_it(home, monkeypatch, version, own):
    added = MCP if own == LM75 else LM75
    assert _fed_by(home, monkeypatch, added, own, version=version) == own
    assert _fed_by(home, monkeypatch, added, version=version) is None
    assert _fed_by(home, monkeypatch, own, added, version=version, broken=[own[0]]) is None
    assert _fed_by(home, monkeypatch, ("lm75", 0x49), ("mcp9808", 0x19), version=version) is None


async def test_without_a_version_the_mcp9808_is_its_own_only_when_no_lm75_is_configured_at_its_place(home, monkeypatch):
    assert _fed_by(home, monkeypatch, LM75, MCP, version=None) == LM75
    assert _fed_by(home, monkeypatch, LM75, MCP, version=None, broken=["lm75"]) is None
    assert _fed_by(home, monkeypatch, ("lm75", 0x49), MCP, version=None) == MCP


async def test_it_takes_what_was_measured_not_what_the_filters_make_of_it():
    from boneio.hardware.sensor.temperature.pct2075 import PCT2075

    sensor = object.__new__(PCT2075)
    sensor._pct = SimpleNamespace(temperature=75.5)
    sensor._id, sensor._stopped, sensor._filters = "t", False, [{"offset": -20}, {"multiply": 1.8}]
    sensor._publish_state = MagicMock()
    seen = []
    sensor._on_temperature = seen.append
    await sensor.async_update(1.0)
    assert seen == [75.5]
    sensor._pct = SimpleNamespace()     # a failed reading
    await sensor.async_update(2.0)
    assert seen == [75.5]

    def broken(_):
        raise ValueError("x")

    sensor._pct, sensor._on_temperature = SimpleNamespace(temperature=70), broken
    await sensor.async_update(3.0)
    assert sensor._publish_state.call_count == 2


async def test_the_panel_is_sent_every_alarm_that_stands():
    from boneio.core.manager.manager import Manager

    manager = object.__new__(Manager)
    manager._websocket_manager = SimpleNamespace(broadcast=AsyncMock())
    manager._alarm_tasks, manager.display = set(), MagicMock()
    low = SimpleNamespace(raised=True, panel_entry=lambda: {"id": "supply_alert"})
    manager.supply_monitor, manager.overheat_monitor = low, SimpleNamespace(raised=False)
    manager.alarms_changed()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    manager.display.show_alarms.assert_called_once_with()
    manager._websocket_manager.broadcast.assert_awaited_once_with(
        {"event_type": "controller_alarms", "alarms": [{"id": "supply_alert"}]}
    )


def test_the_panel_can_name_the_sensor_and_tell_a_new_alarm_from_the_old_one(home):
    home.monitor.sensor_id = "Boardtemperature"
    home.read(75.0, minutes=60)
    first = home.monitor.panel_entry()
    assert first == {"id": "overheat_alert", "value": 75.0, "threshold": 74.0, "raised_at": 4600.0,
                     "sensor_id": "Boardtemperature"}
    home.read(77.0)
    assert home.monitor.panel_entry() == first | {"value": 77.0}
    home.read(70.0)
    home.read(75.0, minutes=60)
    assert home.monitor.panel_entry()["raised_at"] != first["raised_at"]
