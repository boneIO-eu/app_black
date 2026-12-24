"""Remote outputs driven by thermostats, alarms, irrigation and energy sensors.

An OFF that did not reach the device is owed and sent when the device is
back; an energy sensor does not count while its output is unreachable; a
thermostat sends a remote output its state again when it reports another.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

from boneio.components.output.remote import RemoteOutputBase
from boneio.components.sensor import virtual_energy
from boneio.components.sensor.virtual_energy import VirtualEnergySensor
from boneio.components.template.thermostat import BoneIOThermostat
from boneio.const import OFF, ON
from boneio.core.manager.sensors import SensorManager
from boneio.core.manager.templates import TemplateManager
from tests.unit.core.test_zigbee2mqtt_entities import config, settle, started


class Device:
    """A remote device that reports whether it is reachable; ``fail`` loses commands while it is."""

    def __init__(self):
        self.online = True
        self.fail = False
        self.sent: list[str] = []
        self._availability = None

    def register_availability_callback(self, key, cb):
        self._availability = cb
        cb(self.online)

    def set_online(self, online):
        self.online = online
        self._availability(online)

    async def control_output(self, output_id, action, message_bus=None, brightness=None):
        if not self.online or self.fail:
            return False
        self.sent.append(action)
        return True


def remote_output(device, **kwargs) -> RemoteOutputBase:
    output = RemoteOutputBase(id="grzalka", name="Grzalka", device_id="dev", output_id="relay_1",
                              remote_source="can", event_bus=MagicMock(), **kwargs)
    output._device_manager = device
    output._register_state_callback()
    return output


# --- an OFF that did not reach the device ------------------------------------

async def test_an_off_lost_while_the_device_is_away_is_sent_when_it_is_back():
    device = Device()
    output = remote_output(device)
    await output.async_turn_on()

    device.set_online(False)
    await output.async_turn_off()
    assert output.state == ON  # as the device last reported it, not an OFF that never happened

    device.set_online(True)
    await settle()
    assert device.sent == [ON, OFF]
    assert output.state == OFF


async def test_an_on_that_reaches_the_device_cancels_the_owed_off():
    device = Device()
    output = remote_output(device)
    await output.async_turn_on()
    device.fail = True
    await output.async_turn_off()
    device.fail = False
    await output.async_turn_on()

    device.set_online(False)
    device.set_online(True)
    await settle()
    assert device.sent == [ON, ON]
    assert output.state == ON


async def test_an_owed_off_the_device_does_not_take_on_return_stays_owed():
    device = Device()
    output = remote_output(device)
    await output.async_turn_on()
    device.set_online(False)
    await output.async_turn_off()

    device.fail = True
    device.set_online(True)
    await settle()
    device.fail = False
    device.set_online(False)
    device.set_online(True)
    await settle()
    assert device.sent == [ON, OFF]


async def test_turn_off_policy_still_switches_off_on_return_after_an_on_that_did_not_get_through():
    device = Device()
    output = remote_output(device, on_disconnect="turn_off")
    await output.async_turn_on()

    device.set_online(False)
    assert output.state == OFF
    assert await output.async_turn_on() is False

    device.set_online(True)
    await settle()
    assert device.sent == [ON, OFF]
    assert output.state == OFF


async def test_an_off_lost_on_an_offline_zigbee_plug_is_sent_when_it_is_back():
    manager, _, bus = await started()
    output = manager.outputs.get_output("gniazdko")
    await bus.feed("zigbee2mqtt/plug", {"state": "ON"})
    await bus.feed("zigbee2mqtt/plug/availability", {"state": "offline"})

    await output.async_turn_off()
    assert bus.sent == []
    assert output.state == ON

    await bus.feed("zigbee2mqtt/plug/availability", {"state": "online"})
    await settle()
    assert bus.sent == [("zigbee2mqtt/plug/set", {"state": "OFF"})]


def test_a_device_that_does_not_report_reachability_counts_as_reachable():
    class Silent:
        async def control_output(self, **_):
            return True

    assert remote_output(Silent()).available is True
    assert remote_output(Device()).available is True
    device = Device()
    output = remote_output(device)
    device.set_online(False)
    assert output.available is False


# --- energy is not counted while the output is unreachable --------------------

async def test_energy_is_not_counted_while_the_output_is_unreachable(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(virtual_energy, "time", SimpleNamespace(time=time.time, monotonic=lambda: now[0]))
    output = SimpleNamespace(id="grzalka", state=ON, available=True)
    sensor = VirtualEnergySensor(
        id="licznik", name="Licznik", output=output, message_bus=None, event_bus=MagicMock(),
        loop=asyncio.get_running_loop(), topic_prefix="boneio", sensor_type="power", power_usage=3600.0,
    )
    sensor.start_tracking()

    def tick(seconds):
        now[0] += seconds
        sensor._update_consumption()

    tick(30)
    output.available = False
    assert sensor.get_current_power() == 0.0
    tick(30)
    tick(30)
    output.available = True
    assert sensor.get_current_power() == 3600.0
    tick(30)
    assert sensor.get_total_energy() == 60.0  # 1 Wh a second, the 60 s away left out
    sensor.stop_tracking()


async def test_a_local_output_without_reachability_is_always_counted(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(virtual_energy, "time", SimpleNamespace(time=time.time, monotonic=lambda: now[0]))
    output = SimpleNamespace(id="out_01", state=ON)
    sensor = VirtualEnergySensor(
        id="licznik", name="Licznik", output=output, message_bus=None, event_bus=MagicMock(),
        loop=asyncio.get_running_loop(), topic_prefix="boneio", sensor_type="water", flow_rate=3600.0,
    )
    sensor.start_tracking()
    now[0] += 30
    sensor._update_consumption()
    assert sensor.get_total_water() == 30.0
    assert sensor.get_current_flow_rate() == 3600.0
    sensor.stop_tracking()


# --- a thermostat sends a remote output its state again -----------------------

class Heater:
    id = "grzalka"

    def __init__(self, remote):
        self.state = OFF
        self.calls: list[str] = []
        if remote:
            self.is_remote = True

    async def async_turn_on(self):
        self.calls.append(ON)
        self.state = ON

    async def async_turn_off(self):
        self.calls.append(OFF)
        self.state = OFF


def thermostat(output) -> BoneIOThermostat:
    return BoneIOThermostat(id="salon", name="Salon", sensor_ids=["temp"], output=output,
                            message_bus=MagicMock(), event_bus=MagicMock(), topic_prefix="boneio",
                            target_temperature=21.0, hysteresis=0.5)


async def test_a_thermostat_sends_a_remote_output_its_state_again_when_it_reports_another():
    heater = Heater(remote=True)
    t = thermostat(heater)
    t.update_sensor_temperature("temp", 19.0)
    await settle()
    heater.state = OFF  # the ON was lost on the way
    t.update_sensor_temperature("temp", 19.1)
    await settle()
    assert heater.calls == [ON, ON]

    t.update_sensor_temperature("temp", 22.0)
    await settle()
    heater.state = ON  # the OFF was lost on the way
    t.update_sensor_temperature("temp", 21.9)
    await settle()
    t.update_sensor_temperature("temp", 21.9)
    await settle()
    assert heater.calls == [ON, ON, OFF, OFF]


async def test_a_thermostat_leaves_a_local_relay_switched_by_hand():
    heater = Heater(remote=False)
    t = thermostat(heater)
    t.update_sensor_temperature("temp", 19.0)
    await settle()
    heater.state = OFF
    t.update_sensor_temperature("temp", 19.1)
    await settle()
    assert heater.calls == [ON]


# --- templates and energy sensors start on a remote_outputs entry --------------

async def test_thermostat_alarm_and_energy_sensor_start_on_a_remote_outputs_entry():
    manager, _, _ = await started(config())
    remote = manager.outputs.get_output("gniazdko")

    holder = MagicMock()
    holder.outputs = manager.outputs
    holder.config_helper.topic_prefix = "boneio"
    templates = TemplateManager(holder, [
        {"platform": "thermostat", "id": "salon", "sensor_id": "temp", "output_id": "gniazdko"},
        {"platform": "alarm_control_panel", "id": "alarm", "outputs": [{"id": "gniazdko", "type": "siren"}]},
    ])
    assert templates._thermostats.items[0]._output is remote
    assert [o.output for o in templates._alarms.items[0]._outputs] == [remote]

    sensors = SensorManager.__new__(SensorManager)
    sensors._manager = SimpleNamespace(outputs=manager.outputs, _message_bus=None, _event_bus=MagicMock(),
                                       loop=asyncio.get_running_loop(), _topic_prefix="boneio", state_manager=None,
                                       _config_helper=SimpleNamespace(publish_own=True))
    sensors._virtual_energy_sensor_configs = [
        {"name": "Gniazdko", "output_id": "gniazdko", "sensor_type": "power", "power_usage": 100.0},
    ]
    sensors._virtual_energy_sensors = []
    sensors._publish_virtual_energy_discovery = lambda **_: None
    sensors.configure_virtual_energy_sensors()
    assert [s._output for s in sensors._virtual_energy_sensors] == [remote]


async def test_an_on_asked_for_while_the_device_is_away_drops_the_off_owed_before_it():
    device = Device()
    output = remote_output(device)
    await output.async_turn_on()
    device.set_online(False)
    await output.async_turn_off()
    assert await output.async_turn_on() is False

    device.set_online(True)
    await settle()
    assert device.sent == [ON]
    assert output.state == ON


async def test_an_owed_off_survives_a_remote_outputs_reload():
    manager, _, bus = await started()
    await bus.feed("zigbee2mqtt/plug", {"state": "ON"})
    await bus.feed("zigbee2mqtt/plug/availability", {"state": "offline"})
    await manager.outputs.get_output("gniazdko").async_turn_off()

    await manager._reload_remote_outputs()
    await bus.feed("zigbee2mqtt/plug/availability", {"state": "online"})
    await settle()
    assert bus.sent == [("zigbee2mqtt/plug/set", {"state": "OFF"})]


async def test_a_thermostat_does_not_resend_while_the_remote_device_is_away():
    heater = Heater(remote=True)
    t = thermostat(heater)
    t.update_sensor_temperature("temp", 19.0)
    await settle()
    heater.state, heater.available = OFF, False
    t.update_sensor_temperature("temp", 19.1)
    await settle()
    assert heater.calls == [ON]


async def test_a_device_reporting_off_settles_the_owed_off():
    device = Device()
    output = remote_output(device)
    await output.async_turn_on()
    device.fail = True
    await output.async_turn_off()

    output.on_remote_state_change(False)  # switched off at the device itself
    output.on_remote_state_change(True)  # and on again, by hand
    device.fail = False
    device.set_online(False)
    device.set_online(True)
    await settle()

    assert device.sent == [ON]
    assert output.state == ON
