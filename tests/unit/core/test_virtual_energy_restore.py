"""A virtual energy counter must not overwrite its stored total at boot."""

import asyncio
import json
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

mock_gpiod = MagicMock()
sys.modules.setdefault("gpiod", mock_gpiod)
sys.modules.setdefault("gpiod.line", mock_gpiod.line)

from boneio.components.sensor import virtual_energy  # noqa: E402
from boneio.components.sensor.virtual_energy import VirtualEnergySensor  # noqa: E402
from boneio.const import ON  # noqa: E402
from boneio.core.manager.sensors import SensorManager  # noqa: E402
from boneio.core.state import manager as state_module  # noqa: E402
from boneio.core.state.manager import StateManager  # noqa: E402


class _Bus:
    """A broker that connects only when the test says so."""

    def __init__(self):
        self.subscribed = asyncio.Event()
        self.listeners = {}
        self.sent = []

    async def subscribe_and_listen(self, topic, callback, *, retain_aware=False, owner=None):
        self.listeners[topic] = callback

    async def unsubscribe_and_stop_listen(self, topic, owner):
        self.listeners.pop(topic, None)

    async def wait_until_subscribed(self):
        await self.subscribed.wait()

    async def wait_until_caught_up(self):
        """Everything this broker says is handled as it is said."""

    def send_message(self, topic, payload, retain=False, qos=0):
        self.sent.append((topic, payload))


async def test_slow_broker_does_not_reset_the_counter(monkeypatch):
    monkeypatch.setattr(virtual_energy, "RESTORE_GRACE_SECONDS", 0.05)
    bus = _Bus()
    output = MagicMock(id="out_01", state=ON)
    sensor = VirtualEnergySensor(
        id="lamp", name="Lamp", output=output, message_bus=bus, event_bus=MagicMock(),
        loop=asyncio.get_running_loop(), topic_prefix="boneio/x", sensor_type="power", power_usage=3600.0,
    )
    sensor.start_tracking()  # light was on at boot

    await asyncio.sleep(0.2)  # well past the grace, broker still away
    assert bus.sent == []

    bus.subscribed.set()
    await asyncio.sleep(0)
    await bus.listeners["boneio/x/energy/lamp"]("boneio/x/energy/lamp", json.dumps({"energy": 16429.0}))
    await asyncio.sleep(0.01)

    energy = bus.sent[-1][1]["energy"]
    # Stored total plus ~0.2 s at 3600 W (1 Wh per second) — not zero.
    assert 16429.1 < energy < 16430
    sensor.stop_tracking()


async def test_switching_off_counts_the_last_stretch():
    bus = _Bus()
    bus.subscribed.set()
    output = MagicMock(id="out_01", state=ON)
    sensor = VirtualEnergySensor(
        id="lamp", name="Lamp", output=output, message_bus=bus, event_bus=MagicMock(),
        loop=asyncio.get_running_loop(), topic_prefix="boneio/x", sensor_type="power", power_usage=3600.0,
    )
    await asyncio.sleep(0)
    await bus.listeners["boneio/x/energy/lamp"]("boneio/x/energy/lamp", json.dumps({"energy": 100.0}))
    sensor.start_tracking()
    await asyncio.sleep(0.1)
    sensor.start_tracking()  # ON again, e.g. a repeated command: must not restart the stretch
    await asyncio.sleep(0.1)

    output.state = "OFF"  # the event arrives after the output has switched
    sensor.stop_tracking()

    # 0.2 s at 3600 W is 0.2 Wh; the 30 s loop never got to publish it.
    assert bus.sent[-1][1]["energy"] >= 100.19


# ── Totals kept in the state file ───────────────────────────────────────────

TOPIC = "boneio/x/energy/lamp"


class _Clock:
    """time.monotonic for the sensor and the state file, moved by the test."""

    def __init__(self, monkeypatch):
        self.now = 1000.0
        for module in (virtual_energy, state_module):
            monkeypatch.setattr(module, "time", SimpleNamespace(time=time.time, monotonic=lambda: self.now))


def _states(tmp_path, **totals) -> StateManager:
    """The state file as an earlier run left it, read again."""
    path = tmp_path / "state.json"
    if totals:
        path.write_text(json.dumps({"virtual_energy": {"lamp": totals}}), encoding="utf-8")
    return StateManager(str(path))


def _stored(tmp_path) -> dict:
    path = tmp_path / "state.json"
    return json.loads(path.read_text(encoding="utf-8")).get("virtual_energy", {}) if path.exists() else {}


def _sensor(bus, states, state="OFF", publishes=True, **kwargs) -> VirtualEnergySensor:
    kwargs = kwargs or {"sensor_type": "power", "power_usage": 3600.0}  # 1 Wh a second
    return VirtualEnergySensor(
        id="lamp", name="Lamp", output=MagicMock(id="out_01", state=state), message_bus=bus, event_bus=MagicMock(),
        loop=asyncio.get_running_loop(), topic_prefix="boneio/x", state_manager=states,
        publishes=publishes, **kwargs,
    )


async def _replay(bus, **payload) -> None:
    """The broker answers the subscription with what it holds."""
    bus.subscribed.set()
    await asyncio.sleep(0)
    await bus.listeners[TOPIC](TOPIC, json.dumps(payload), retained=True)
    await asyncio.sleep(0)


async def _no_replay(bus) -> None:
    bus.subscribed.set()
    await asyncio.sleep(0.05)


@pytest.fixture(autouse=True)
def quick_flush(monkeypatch):
    monkeypatch.setattr(state_module, "FLUSH_GATHER_SECONDS", 0.01)


@pytest.fixture
def short_grace(monkeypatch):
    monkeypatch.setattr(virtual_energy, "RESTORE_GRACE_SECONDS", 0.01)


async def test_a_total_survives_a_restart_without_a_broker(monkeypatch, tmp_path, short_grace):
    clock = _Clock(monkeypatch)
    states = _states(tmp_path)
    first = _sensor(_Bus(), states, state=ON)
    first._message_bus.subscribed.set()
    await asyncio.sleep(0.05)
    first.start_tracking()
    await asyncio.sleep(0)
    clock.now += 100
    first.store_total()  # what the shutdown does, the output still on
    states.cancel_pending_and_save()
    first._virtual_sensors_task.cancel()

    bus = _Bus()
    second = _sensor(bus, _states(tmp_path))
    assert second.get_total_energy() == 100.0  # the panel sees it before the broker had its chance
    await _no_replay(bus)
    second.start_tracking()
    clock.now += 5
    second.stop_tracking()
    assert bus.sent[-1] == (TOPIC, {"power": 0.0, "energy": 105.0})


@pytest.mark.parametrize(
    ("in_file", "retained", "total"),
    [(None, 16429.0, 16429.0), (100.0, 16429.0, 16429.0), (16429.5, 16429.0, 16429.5), (16429.0, 16429.0, 16429.0)],
)
async def test_the_larger_of_the_file_and_the_broker_wins(tmp_path, in_file, retained, total):
    bus = _Bus()
    sensor = _sensor(bus, _states(tmp_path, **({"energy": in_file} if in_file else {})))
    await _replay(bus, power=0, energy=retained)
    assert sensor.get_total_energy() == total


async def test_what_was_counted_before_the_broker_answered_is_added_once(monkeypatch, tmp_path):
    clock = _Clock(monkeypatch)
    bus = _Bus()
    sensor = _sensor(bus, _states(tmp_path, energy=100.0), state=ON)
    sensor.start_tracking()
    clock.now += 7
    sensor.store_total()  # saved meanwhile: the comparison stays with what the file had at the start
    await _replay(bus, energy=150.0)
    assert sensor.get_total_energy() == 157.0
    sensor.stop_tracking()


async def test_the_stored_total_told_twice_counts_once(tmp_path):
    bus = _Bus()
    sensor = _sensor(bus, _states(tmp_path))
    bus.subscribed.set()
    await asyncio.sleep(0)
    told = bus.listeners[TOPIC]
    await asyncio.gather(*(told(TOPIC, json.dumps({"energy": 50.0})) for _ in range(2)))
    assert sensor.get_total_energy() == 50.0


async def test_a_total_only_the_broker_had_is_on_disk_before_the_topic_is_let_go(tmp_path):
    """The first start of this version: the retained copy is the only one until the file has it."""
    bus = _Bus()
    on_disk = []

    async def unsubscribe(topic, owner):
        on_disk.append(_stored(tmp_path))
        bus.listeners.pop(topic, None)

    bus.unsubscribe_and_stop_listen = unsubscribe
    _sensor(bus, _states(tmp_path), publishes=False)
    await _replay(bus, energy=16429.0)
    await asyncio.sleep(0.1)
    assert on_disk == [{"lamp": {"energy": 16429.0}}]


@pytest.mark.parametrize("failure", ["refused", "raises", "endless"])
async def test_only_a_confirmed_save_lets_the_only_copy_go(tmp_path, monkeypatch, failure):
    bus = _Bus()
    states = _states(tmp_path)
    release = threading.Event()

    def replace(_payload):
        if failure == "raises":
            raise RuntimeError("no executor")
        if failure == "endless":
            release.wait(5)
        return False

    monkeypatch.setattr(states, "_replace_file", replace)
    sensor = _sensor(bus, states, publishes=False)
    try:
        await _replay(bus, energy=16429.0)
        await asyncio.sleep(0.1)
        assert TOPIC in bus.listeners  # not let go
        assert sensor.get_total_energy() == 16429.0
        assert bus.sent[-1] == (TOPIC, {"power": 0.0, "energy": 16429.0})  # but in use
    finally:
        release.set()


async def test_a_total_heard_after_giving_up_is_taken_when_larger(tmp_path, monkeypatch, short_grace):
    """The rule: what is larger than anything this run has sent is the stored total, late."""
    clock = _Clock(monkeypatch)
    bus = _Bus()
    sensor = _sensor(bus, _states(tmp_path), state=ON)
    await _no_replay(bus)
    sensor.start_tracking()
    await asyncio.sleep(0)
    clock.now += 5
    sensor._update_consumption()
    hear = bus.listeners[TOPIC]
    await hear(TOPIC, json.dumps({"energy": 5.0}), retained=False)  # its own publication, coming back
    await hear(TOPIC, "", retained=True)
    assert sensor.get_total_energy() == 5.0
    await hear(TOPIC, json.dumps({"energy": 1000.0}), retained=True)
    assert sensor.get_total_energy() == 1005.0  # what was counted meanwhile is added
    assert bus.sent[-1][1]["energy"] == 1005.0  # and the broker's copy is put right at once
    sensor.stop_tracking()


async def test_its_own_total_replayed_after_giving_up_counts_once(tmp_path, monkeypatch, short_grace):
    clock = _Clock(monkeypatch)
    bus = _Bus()
    sensor = _sensor(bus, _states(tmp_path, energy=100.0), state=ON)
    await _no_replay(bus)
    sensor.start_tracking()
    clock.now += 5
    sensor._update_consumption()
    await bus.listeners[TOPIC](TOPIC, json.dumps({"energy": 105.0}), retained=True)  # after a reconnect
    assert sensor.get_total_energy() == 105.0
    sensor.stop_tracking()


async def test_the_grace_ends_only_once_the_broker_was_heard_out(tmp_path, short_grace):
    """A connection lost during the grace proves nothing: the wait starts over with the next one."""
    bus = _Bus()
    heard_out = asyncio.Event()
    asked = []

    async def caught_up():
        asked.append(1)
        if not heard_out.is_set():
            raise ConnectionError("lost")

    bus.wait_until_caught_up = caught_up
    sensor = _sensor(bus, _states(tmp_path), state=ON)
    sensor.start_tracking()
    await _no_replay(bus)
    assert len(asked) > 1 and bus.sent == []
    heard_out.set()
    await asyncio.sleep(0.05)
    assert bus.sent
    sensor.stop_tracking()


async def test_a_total_equal_as_sent_is_not_written_again(tmp_path, monkeypatch):
    """The broker has the rounded total, the file the exact one."""
    for in_file, retained in ((99.9996, 100.0), (100.0004, 100.0)):
        states = _states(tmp_path, energy=in_file)
        monkeypatch.setattr(states, "_replace_file", MagicMock(return_value=True))
        bus = _Bus()
        sensor = _sensor(bus, states)
        await _replay(bus, energy=retained)
        await asyncio.sleep(0.1)
        states._replace_file.assert_not_called()
        assert sensor.get_total_energy() == 100.0
        assert TOPIC not in bus.listeners


async def test_one_write_stores_the_totals_of_all(tmp_path, monkeypatch):
    states = _states(tmp_path)
    writes = []
    monkeypatch.setattr(states, "_replace_file", lambda payload: writes.append(json.loads(payload)) or True)
    results = await asyncio.gather(*(_flushed(states, n) for n in range(20)))
    assert results == [True] * 20
    assert [len(w["virtual_energy"]) for w in writes] == [20]


async def _flushed(states, n) -> bool:
    states._state.setdefault("virtual_energy", {})[f"ves{n}"] = {"energy": n}
    return await states.flush()


@pytest.mark.parametrize("state", ["OFF", ON])
async def test_with_publishing_off_a_stored_total_goes_out_without_the_broker(tmp_path, state):
    bus = _Bus()  # never answers
    sensor = _sensor(bus, _states(tmp_path, energy=100.0), state=state, publishes=False)
    if state == ON:
        sensor.start_tracking()
    await asyncio.sleep(0.02)
    assert bus.sent[0][1]["energy"] == pytest.approx(100.0, abs=0.1)
    assert bus.sent[0][1]["power"] == (3600.0 if state == ON else 0.0)
    before = sensor.get_total_energy()
    await _replay(bus, energy=16429.0)  # the broker, later, with more
    assert bus.sent[-1][1]["energy"] >= 16429.0 + before - 100.0
    sensor.stop_tracking()


async def test_with_publishing_off_and_no_total_in_the_file_the_broker_is_asked_first(tmp_path):
    bus = _Bus()
    sensor = _sensor(bus, _states(tmp_path), state=ON, publishes=False)
    sensor.start_tracking()
    await asyncio.sleep(0.05)
    assert bus.sent == []
    sensor.stop_tracking()


async def test_a_reload_before_the_restore_does_not_publish_over_the_stored_total(tmp_path):
    bus = _Bus()
    sensor = _sensor(bus, _states(tmp_path))
    sensors = SensorManager.__new__(SensorManager)
    sensors._virtual_energy_sensors = [sensor]
    await sensors._broadcast_virtual_energy_states()
    assert bus.sent == []
    await _replay(bus, energy=16429.0)
    assert bus.sent == [(TOPIC, {"power": 0.0, "energy": 16429.0})]  # what the reload wanted to say


async def test_a_water_total_is_kept_too(monkeypatch, tmp_path, short_grace):
    clock = _Clock(monkeypatch)
    states = _states(tmp_path, water=12.5)
    bus = _Bus()
    sensor = _sensor(bus, states, sensor_type="water", flow_rate=3600.0)
    await _no_replay(bus)
    sensor.start_tracking()
    clock.now += 2
    sensor.stop_tracking()
    states.cancel_pending_and_save()
    assert bus.sent[-1][1]["water"] == 14.5
    assert _stored(tmp_path) == {"lamp": {"water": 14.5}}


@pytest.mark.parametrize("junk", [None, "12", -5, True, float("nan"), [1]])
async def test_a_damaged_value_in_the_file_counts_as_none(tmp_path, junk):
    bus = _Bus()
    sensor = _sensor(bus, _states(tmp_path, energy=junk))
    assert sensor.get_total_energy() == 0.0
    await _replay(bus, energy=7.0)
    assert sensor.get_total_energy() == 7.0


async def test_a_clock_set_back_takes_nothing_off(monkeypatch, tmp_path):
    clock = _Clock(monkeypatch)
    wall = [5000.0]
    virtual_energy.time.time = lambda: wall[0]
    sensor = _sensor(_Bus(), _states(tmp_path, energy=10.0), state=ON)
    sensor.start_tracking()
    clock.now += 1
    wall[0] = 1000.0
    sensor.stop_tracking()
    assert sensor.get_total_energy() == 11.0


async def test_the_file_is_written_rarely_while_the_output_is_on(monkeypatch, tmp_path):
    clock = _Clock(monkeypatch)
    states = _states(tmp_path)
    writes = []
    monkeypatch.setattr(states, "_replace_file", lambda payload: writes.append(json.loads(payload)) or True)
    monkeypatch.setattr(states, "_loop", MagicMock(call_later=lambda _delay, _save: states._save_state() and None))
    sensor = _sensor(_Bus(), states, state=ON)
    sensor.start_tracking()
    for _ in range(60):  # half an hour of readings
        clock.now += 30
        sensor._update_consumption()
    assert len(writes) == 3
    assert writes[-1]["virtual_energy"]["lamp"]["energy"] == 1800.0
    clock.now += 30
    sensor.stop_tracking()
    assert len(writes) == 4  # switched off: together with the output's own state
    assert writes[-1]["virtual_energy"]["lamp"]["energy"] == 1830.0


async def test_counting_goes_on_into_the_file_while_the_broker_is_away(monkeypatch, tmp_path):
    monkeypatch.setattr(virtual_energy, "UPDATE_SECONDS", 0.01)
    states = _states(tmp_path)
    bus = _Bus()
    sensor = _sensor(bus, states, state=ON)
    sensor.start_tracking()
    await asyncio.sleep(0.1)
    assert states.get("virtual_energy", "lamp")["energy"] > 0
    assert bus.sent == []
    sensor.stop_tracking()


async def test_the_manager_stores_every_total_even_if_one_fails():
    sensors = SensorManager.__new__(SensorManager)
    bad, good = MagicMock(store_total=MagicMock(side_effect=ValueError)), MagicMock()
    sensors._virtual_energy_sensors = [bad, good]
    sensors.store_energy_totals()
    good.store_total.assert_called_once_with()


async def test_a_sensor_taken_out_stops_listening(tmp_path, short_grace):
    bus = _Bus()
    sensor = _sensor(bus, _states(tmp_path))
    await _no_replay(bus)
    assert TOPIC in bus.listeners  # still, after giving up
    await sensor.close()
    assert TOPIC not in bus.listeners
