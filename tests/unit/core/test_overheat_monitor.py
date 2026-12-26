"""OverheatMonitor: an hour above 74 °C raises the alarm, 72 °C ends it, and only the board's sensor feeds it."""

import asyncio
import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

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


def test_72_starts_the_hour_again_and_what_lies_between_goes_on_only_once_started(home):
    home.read(75.0, minutes=50)
    home.read(72.0)
    home.read(73.0, minutes=60)     # not started: it was not above 74 since
    assert not home.monitor.raised
    home.read(75.0, minutes=20)
    home.read(73.0, minutes=39)
    assert not home.monitor.raised
    home.read(73.0, minutes=1)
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


def test_what_is_said_holds_between_the_two_temperatures_as_well(home, caplog):
    home.read(75.0)
    home.read(73.0, minutes=60)
    said = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"] + [_errors(home)[0]["message"]]
    assert len(said) == 2 and all("73.0 °C, the limit is 74 °C" in text for text in said)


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


def _attach(home, *sensors, version="1.1"):
    from boneio.core.manager.sensors import SensorManager

    manager = object.__new__(SensorManager)
    home.manager.overheat_monitor = home.monitor
    home.manager._config_helper.version = version
    home.monitor.attached = False
    manager._manager = home.manager
    made = []
    for section, address in sensors:
        made.append(SimpleNamespace(id=f"{section}{address}", _on_temperature=None))
        manager._attach_overheat(made[-1], section, address, 60)
    return [sensor._on_temperature is not None for sensor in made]


def test_only_the_boards_own_sensor_feeds_it(home):
    assert _attach(home, ("lm75", 0x49), ("mcp9808", 0x48), ("lm75", 0x18), ("lm75", 0x48)) == [False, False, False, True]
    assert home.monitor.sensor_id == "lm7572"
    assert _attach(home, ("mcp9808", 0x18)) == [True]


def test_one_sensor_feeds_it_never_two(home):
    assert _attach(home, ("lm75", 0x48), ("mcp9808", 0x18)) == [True, False]


@pytest.mark.parametrize("version", ["0.2", "0.3"])
def test_an_lm75_added_to_a_controller_that_came_without_one_is_not_its_own(home, version):
    assert _attach(home, ("lm75", 0x48), ("mcp9808", 0x18), version=version) == [False, True]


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


async def test_the_configured_sensor_is_attached_with_its_interval_and_id(home, monkeypatch):
    from boneio.core.manager.sensors import SensorManager
    from boneio.core.utils import TimePeriod
    from boneio.hardware.sensor.temperature.pct2075 import PCT2075

    monkeypatch.setattr(PCT2075, "SensorClass", MagicMock(__name__="PCT2075"))
    home.manager.overheat_monitor = home.monitor
    home.monitor.attached = False
    home.manager._i2cbusio = home.manager._message_bus = home.manager.event_bus = MagicMock()
    home.manager.append_task = lambda coro, name, **_: None
    home.manager._config_helper.device_type = "32x10a"
    manager = object.__new__(SensorManager)
    manager._manager = home.manager
    sensor = manager._create_temp_sensor(
        "lm75", {"id": "Board temperature", "address": 0x48, "update_interval": TimePeriod(minutes=20)}
    )
    assert sensor is not None and sensor._on_temperature == home.monitor.observe
    assert home.monitor.attached and home.monitor.sensor_id == sensor.id and home.monitor._max_gap == 1800
