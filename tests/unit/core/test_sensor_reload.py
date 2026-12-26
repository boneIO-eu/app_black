"""A save of the ADC or 1-Wire sensors leaves them reading as after a start.

The sensors are the real ones, on files instead of hardware, and each reload
reads a real config.yaml: durations as text, defaults left out.
"""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("W1THERMSENSOR_NO_KERNEL_MODULE", "1")

import w1thermsensor  # noqa: E402

from boneio.core.config.config_helper import ConfigHelper  # noqa: E402
from boneio.core.config.yaml_util import load_config_from_file  # noqa: E402
from boneio.core.manager.sensors import SensorManager  # noqa: E402
from boneio.core.utils import TimePeriod  # noqa: E402
from boneio.core.utils.async_updater import AsyncUpdater  # noqa: E402
from boneio.hardware.analog import adc as adc_module  # noqa: E402

HEAD = "boneio: {name: black, device_type: 32x10a, version: '1.1'}\n"
ADC = "adc: [{id: supply, pin: P9_33, update_interval: 20s}]\n"
ONE_WIRE = "sensor: [{id: floor, address: 28-0000098c7df0, update_interval: 20s}]\n"


class House:
    """The sensors of one config.yaml, as the application builds and reloads them."""

    def __init__(self, path) -> None:
        self.path = path
        self.tasks: list[asyncio.Task] = []
        self.sent: list[tuple[str, object]] = []

    def start(self, text: str) -> House:
        self.path.write_text(HEAD + text, encoding="utf-8")
        self.helper = ConfigHelper(name="black", serial_override="blk0001", config_file_path=str(self.path))
        config = load_config_from_file(str(self.path))
        self.manager = MagicMock(
            _config_helper=self.helper, config_helper=self.helper, _topic_prefix="boneio/blk0001",
            append_task=lambda coro, name, **_kw: self.tasks.append(asyncio.create_task(coro(), name=name)),
            send_message=lambda topic, payload, **_kw: self.sent.append((topic, payload)),
        )
        self.manager._message_bus.send_message = self.manager.send_message
        self.manager.publish_ha_discovery = lambda id, ha_type, payload: self.helper.add_autodiscovery_msg(
            topic=f"homeassistant/{ha_type}/blk0001/{id}/config", ha_type=ha_type, payload=payload)
        sensors = self.sensors = SensorManager.__new__(SensorManager)
        sensors.failed_at_start = {("sensor", "sensor"): [], ("adc", "adc"): []}
        sensors._manager = self.manager
        sensors._temp_sensors, sensors._dallas_sensors, sensors._sun_sensors, sensors._adc_sensors = [], [], [], []
        sensors._configure_dallas_sensors(dallas=None, sensors=config.get("sensor"))
        sensors._configure_adc(config.get("adc"))
        return self

    async def save(self, text: str) -> None:
        self.path.write_text(HEAD + text, encoding="utf-8")
        self.helper.reload_config()
        await self.sensors.reload_adc_sensors()
        await self.sensors.reload_dallas_sensors()

    def __getitem__(self, sensor_id: str):
        return next(s for s in (*self.sensors._adc_sensors, *self.sensors._dallas_sensors) if s.id == sensor_id)

    async def read(self, sensor_id: str):
        """The value after the sensor's own loop has read once more."""
        sensor = self[sensor_id]
        sensor._state = None
        sensor.request_update()
        async with asyncio.timeout(2):
            while sensor.state is None:
                await asyncio.sleep(0.01)
        return sensor.state

    def running(self) -> list[str]:
        return [task.get_name() for task in self.tasks if not task.done()]

    def announced(self) -> list[str]:
        return [m["topic"].split("/")[-2] for m in self.helper.autodiscovery_msgs]


@pytest.fixture
async def house(tmp_path, monkeypatch):
    iio = tmp_path / "iio"
    iio.mkdir()
    for number in range(7):
        (iio / f"in_voltage{number}_raw").write_text("2048")
    monkeypatch.setattr(adc_module, "IIO_DEVICE_PATH", iio)
    monkeypatch.setattr(w1thermsensor, "W1ThermSensor",
                        lambda sensor_type, sensor_id: SimpleNamespace(get_temperature=lambda: 21.23456))
    made = House(tmp_path / "config.yaml")
    yield made
    for task in made.tasks:
        task.cancel()
    await asyncio.gather(*made.tasks, return_exceptions=True)


@pytest.mark.parametrize(("text", "sensor_id", "value"), [(ADC, "supply", 0.9), (ONE_WIRE, "floor", 21.23)])
async def test_a_save_that_changes_nothing_changes_no_reading(house, text, sensor_id, value):
    house.start(text)
    assert await house.read(sensor_id) == value

    await house.save(text)

    assert await house.read(sensor_id) == value
    assert await house.read(sensor_id) == value  # the wait between the two is the interval's
    assert house.running() == [sensor_id]
    assert house[sensor_id]._update_interval == TimePeriod(seconds=20)


@pytest.mark.parametrize(("text", "sensor_id", "value"), [(ADC, "supply", 0.9), (ONE_WIRE, "floor", 21.23)])
async def test_a_sensor_added_by_a_save_reads_as_after_a_start(house, text, sensor_id, value):
    await house.start("").save(text)
    assert await house.read(sensor_id) == value
    assert await house.read(sensor_id) == value
    assert house.running() == [sensor_id]


@pytest.mark.parametrize(("text", "sensor_id", "raw"), [
    ("adc: [{id: supply, pin: P9_33%s}]\n", "supply", 0.5),
    ("sensor: [{id: floor, address: 28-0000098c7df0%s}]\n", "floor", 21.2),
])
async def test_changed_filters_and_interval_take_effect_at_once(house, text, sensor_id, raw):
    house.start(text % ", update_interval: 1h")
    await house.read(sensor_id)

    await house.save(text % ", update_interval: 1h, filters: [{round: 1}]")
    async with asyncio.timeout(2):
        while house[sensor_id].state != raw:
            await asyncio.sleep(0.01)

    # Taken out of the file: the default, not what it was.
    await house.save(text % "")
    assert house[sensor_id]._update_interval == TimePeriod(seconds=60)


@pytest.mark.parametrize(("before", "after", "gone", "new"), [
    (ADC, ADC.replace("supply", "mains"), "supply", ["mains"]),
    (ONE_WIRE, ONE_WIRE.replace("floor", "hall"), "floor", ["hall"]),
    (ADC, "", "supply", []),
    (ONE_WIRE, "", "floor", []),
])
async def test_a_sensor_taken_out_or_given_another_id_stops(house, before, after, gone, new):
    house.start(before)
    await house.read(gone)

    await house.save(after)
    for sensor_id in new:
        await house.read(sensor_id)
    await asyncio.sleep(0.05)

    assert house.running() == new
    assert house.announced() == new
    assert (f"homeassistant/sensor/blk0001/{gone}/config", None) in house.sent


@pytest.mark.parametrize(("text", "sensor_id", "wrong"), [
    (ADC, "supply", ("20s", "soon")), (ADC, "supply", ("P9_33", "P9_1")), (ADC, "supply", ("pin: P9_33, ", "")),
    (ONE_WIRE, "floor", ("20s", "soon")), (ONE_WIRE, "floor", ("address: 28-0000098c7df0, ", "")),
])
async def test_a_sensor_whose_entry_does_not_read_goes_on_as_it_was(house, text, sensor_id, wrong):
    house.start(text)
    before = house[sensor_id]
    value = await house.read(sensor_id)

    with pytest.raises(RuntimeError, match=sensor_id):
        await house.save(text.replace(*wrong))

    assert house[sensor_id] is before and await house.read(sensor_id) == value
    assert house.running() == house.announced() == [sensor_id]


@pytest.mark.parametrize(("text", "sensor_id"), [(ADC, "supply"), (ONE_WIRE, "floor")])
async def test_a_sensor_hidden_from_home_assistant_is_taken_out_of_it(house, text, sensor_id):
    house.start(text)
    assert house.announced() == [sensor_id]

    await house.save(text.replace("20s", "20s, show_in_ha: false"))

    assert house.announced() == []
    assert (f"homeassistant/sensor/blk0001/{sensor_id}/config", None) in house.sent
    assert house.running() == [sensor_id]


@pytest.mark.parametrize(("text", "sensor_id", "nothing"), [
    (ADC, "supply", ("boneio/blk0001/adc/supply", "None")),
    (ONE_WIRE, "floor", ("boneio/blk0001/sensor/floor", {"state": None})),
])
async def test_a_reading_that_raises_leaves_the_sensor_without_a_value(house, monkeypatch, caplog, text, sensor_id, nothing):
    """Its task is one of those the application runs as long as none of them raises."""
    house.start(text)
    await house.read(sensor_id)
    sensor = house[sensor_id]
    update = "update" if sensor_id == "supply" else "async_update"
    with monkeypatch.context() as patch:
        patch.setattr(type(sensor), update, MagicMock(side_effect=TypeError("a bug")))
        house.sent.clear()
        sensor.request_update()
        await asyncio.sleep(0.05)

    assert sensor.state is None and house.sent == [nothing]
    assert house.running() == [sensor_id]
    assert f"{sensor_id}: " in caplog.text and "a bug" in caplog.text
    assert await house.read(sensor_id)


async def test_a_fault_is_told_in_full_once_then_once_a_minute_and_when_it_is_over(house, monkeypatch, caplog):
    caplog.set_level("INFO")
    clock = {"now": 1000.0}
    monkeypatch.setattr("boneio.core.utils.async_updater._now", lambda: clock["now"])
    house.start(ADC)
    await house.read("supply")
    sensor = house["supply"]

    async def update(after: float) -> list[tuple[str, bool]]:
        """What one more update logs: the level of each line, and whether it has a traceback."""
        caplog.clear()
        clock["now"] += after
        sensor.request_update()
        await asyncio.sleep(0.02)
        return [(r.levelname, bool(r.exc_info)) for r in caplog.records if r.name == "boneio.core.utils.async_updater"
                and r.levelno > 10]

    def one(*_args, **_kwargs):
        raise TypeError(f"a bug at {clock['now']}")

    def another(*_args, **_kwargs):
        raise KeyError("another")

    with monkeypatch.context() as patch:
        patch.setattr(type(sensor), "update", one)
        assert await update(0) == [("ERROR", True)]
        assert [await update(20) for _ in range(6)] == [[], [], [("ERROR", False)], [], [], [("ERROR", False)]]
        patch.setattr(type(sensor), "update", another)
        assert await update(1) == [("ERROR", True)]
        patch.setattr(type(sensor), "update", one)
        assert await update(1) == []                      # told of already
    assert await update(1) == [("INFO", False)]
    assert await update(1) == []
    with monkeypatch.context() as patch:
        patch.setattr(type(sensor), "update", one)
        assert await update(1) == [("ERROR", True)]       # it worked in between


async def test_an_update_that_raises_is_tried_again_no_sooner_than_in_a_minute(house, monkeypatch):
    calls = []

    class Broken(AsyncUpdater):
        id = "broken"

        def update(self, timestamp: float) -> None:
            calls.append(timestamp)

    house.start("")
    broken = Broken(manager=house.manager, update_interval="20s")  # no TimePeriod: the wait cannot be read
    await asyncio.sleep(0.05)
    assert len(calls) == 1 and house.running() == ["broken"]
    broken.request_update()
    await asyncio.sleep(0.05)
    assert len(calls) == 2 and house.running() == ["broken"]
