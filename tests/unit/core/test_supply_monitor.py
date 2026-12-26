"""SupplyMonitor: when the low-supply alarm rises and clears."""

import json
from types import SimpleNamespace

from boneio.core.manager.supply_monitor import SupplyMonitor


def _monitor():
    sent = []
    manager = SimpleNamespace(
        _hardware_errors=[{"type": "expander", "id": "mcp1"}],
        _topic_prefix="boneio/test",
        send_message=lambda topic, payload, retain: sent.append((topic, json.loads(payload))),
        alarms_changed=lambda: None,
    )
    monitor = SupplyMonitor(manager)
    monitor.attach()
    return monitor, manager, sent


def _states(sent):
    return [p["state"] for t, p in sent if t.endswith("/supply/state")]


def test_one_low_reading_is_not_an_alarm():
    monitor, manager, sent = _monitor()
    monitor.observe(11.6)
    monitor.observe(23.9)
    monitor.observe(11.6)
    assert not monitor.raised
    assert sent == []


def test_two_low_readings_raise_and_recovery_clears():
    monitor, manager, sent = _monitor()
    monitor.observe(11.62)
    monitor.observe(11.63)
    assert monitor.raised
    power = [e for e in manager._hardware_errors if e["type"] == "power"]
    assert len(power) == 1 and power[0]["voltage"] == 11.63
    assert manager._hardware_errors[0]["type"] == "expander"  # others untouched
    assert _states(sent) == ["ON"]

    monitor.observe(21.0)  # inside the hysteresis band: still low
    assert monitor.raised
    monitor.observe(22.8)
    assert not monitor.raised
    assert [e["type"] for e in manager._hardware_errors] == ["expander"]
    assert _states(sent) == ["ON", "OFF"]


def test_without_a_supply_ina_nothing_is_published():
    monitor, manager, sent = _monitor()
    monitor.attached = False
    monitor.publish_state()
    assert sent == []
    assert monitor.describe() == "not measured (no supply INA)"


def _sensor_manager(monitor, manager):
    from boneio.core.manager.sensors import SensorManager

    sm = object.__new__(SensorManager)
    manager.supply_monitor = monitor
    sm._manager = manager
    return sm


def test_ina219_config_on_an_ina226_chip_keeps_the_alarm_off(monkeypatch):
    from boneio.hardware.i2c.ina226_driver import INA226_I2C

    monitor, manager, sent = _monitor()
    monitor.attached = False
    monkeypatch.setattr(INA226_I2C, "detect", staticmethod(lambda address: True))
    ina = SimpleNamespace(_on_voltage=None)
    _sensor_manager(monitor, manager)._attach_supply(ina, 0x40, "ina219")
    assert ina._on_voltage is None and not monitor.attached
    assert manager._hardware_errors[-1]["sensor_type"] == "ina219"


def test_the_board_ina_feeds_the_monitor_other_addresses_do_not(monkeypatch):
    from boneio.hardware.i2c.ina226_driver import INA226_I2C

    monitor, manager, sent = _monitor()
    monitor.attached = False
    monkeypatch.setattr(INA226_I2C, "detect", staticmethod(lambda address: False))
    sm = _sensor_manager(monitor, manager)
    other = SimpleNamespace(_on_voltage=None)
    sm._attach_supply(other, 0x41, "ina219")
    assert other._on_voltage is None and not monitor.attached
    board = SimpleNamespace(_on_voltage=None)
    sm._attach_supply(board, 0x40, "ina219")
    assert board._on_voltage == monitor.observe and monitor.attached
