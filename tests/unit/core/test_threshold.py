"""A threshold: any numeric sensor turned into a binary sensor with actions."""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

mock_gpiod = MagicMock()
sys.modules.setdefault("gpiod", mock_gpiod)
sys.modules.setdefault("gpiod.line", mock_gpiod.line)

from boneio.components.input.remote.base import RemoteInputBase  # noqa: E402
from boneio.components.input.threshold import ThresholdInput  # noqa: E402
from boneio.core.events import EventBus  # noqa: E402
from boneio.core.manager.action_conditions import precompile_conditions, should_execute_action  # noqa: E402
from boneio.core.manager.manager import Manager  # noqa: E402
from boneio.core.manager.remote_input_registrar import RemoteInputRegistrar  # noqa: E402
from boneio.models import SensorState  # noqa: E402
from boneio.models.events import SensorEvent  # noqa: E402

SENSOR = "zigbee_0x00158d0004d5e6f7_temperature"


def make(above=None, below=None, hysteresis=0.0) -> tuple[ThresholdInput, list]:
    threshold = ThresholdInput(
        id="salon_za_cieplo", name="Salon za ciepło", sensor_id=SENSOR, above=above, below=below,
        hysteresis=hysteresis, event_bus=MagicMock(), actions={},
    )
    seen: list = []
    threshold.press_callback = lambda click_type, duration=None, start_time=None, publish_only=False: seen.append(
        (click_type, publish_only)
    )
    return threshold, seen


def feed(threshold: ThresholdInput, *values) -> None:
    for value in values:
        threshold.on_value(value)


def live(seen: list) -> list:
    """The transitions that run actions."""
    return [click for click, publish_only in seen if not publish_only]


async def test_crossing_above_with_hysteresis_presses_once_and_releases_once():
    threshold, seen = make(above=25, hysteresis=0.5)
    feed(threshold, 24.9, 25.1)
    assert live(seen) == ["pressed"]
    # Oscillating around the threshold, inside the hysteresis: nothing.
    feed(threshold, 24.8, 25.1, 24.8, 25.3, 24.5001)
    assert live(seen) == ["pressed"]
    assert threshold.is_active is True
    feed(threshold, 24.4)
    assert live(seen) == ["pressed", "released"]
    assert threshold.is_active is False


async def test_below_turns_on_under_and_off_at_below_plus_hysteresis():
    threshold, seen = make(below=18, hysteresis=1)
    feed(threshold, 19, 17.9, 18.5, 18.9)
    assert live(seen) == ["pressed"]
    feed(threshold, 19)
    assert live(seen) == ["pressed", "released"]


async def test_a_band_is_on_inside_and_off_outside():
    threshold, seen = make(above=18, below=25)
    feed(threshold, 10, 20, 26, 20, 17)
    assert live(seen) == ["pressed", "released", "pressed", "released"]


async def test_the_first_reading_sets_the_state_without_actions():
    threshold, seen = make(above=25)
    feed(threshold, 30)
    assert seen == [("pressed", True)]
    assert threshold.is_active is True
    feed(threshold, 31)
    assert seen == [("pressed", True)]


@pytest.mark.parametrize("value", ["unavailable", None, "", float("nan")])
async def test_a_value_that_is_not_a_number_is_ignored(value):
    threshold, seen = make(above=25)
    feed(threshold, 20, value, 30)
    assert seen == [("released", True), ("pressed", False)]


async def test_a_sensor_event_feeds_the_value():
    threshold, seen = make(above=25)
    for value in (20.0, 26.0):
        threshold.on_sensor_event(SensorEvent(entity_id=SENSOR, state=SensorState(
            id=SENSOR, name="t", state=value, unit="°C", timestamp=0.0)))
    assert live(seen) == ["pressed"]


async def test_a_condition_on_the_threshold_reads_it_as_a_binary_sensor():
    threshold, _ = make(above=25)
    manager = Manager.__new__(Manager)
    manager._pending_delayed_actions = {}
    manager.inputs = SimpleNamespace(get_input={"salon_za_cieplo": threshold}.get)
    compiled = precompile_conditions({"condition": {
        "type": "state", "entity": "binary_sensor", "entity_id": "salon_za_cieplo", "state": "is_on"}})
    feed(threshold, 20)
    assert should_execute_action(compiled, datetime.now(), manager._resolve_entity_state) is False
    feed(threshold, 26)
    assert should_execute_action(compiled, datetime.now(), manager._resolve_entity_state) is True


# ── registration ─────────────────────────────────────────────────────────


def _registrar() -> tuple[RemoteInputRegistrar, EventBus, MagicMock]:
    bus = EventBus(loop=asyncio.get_running_loop())
    manager = MagicMock()
    manager._event_bus = bus
    manager.parse_actions.side_effect = lambda pin, actions: actions
    discovery = MagicMock()
    return RemoteInputRegistrar(manager, ha_discovery_fn=discovery), bus, discovery


def _config(sensor_id=SENSOR, **over):
    return [{"id": "salon_za_cieplo", "name": "Salon", "sensor_id": sensor_id, "above": 25, "hysteresis": 0.5,
             "show_in_ha": False, "actions": {"pressed": [{"action": "output"}]}, **over}]


async def test_a_registered_threshold_is_an_input_listening_to_its_sensor():
    registrar, bus, _ = _registrar()
    inputs: dict = {}
    registrar.register_thresholds(inputs, _config())
    threshold = inputs["salon_za_cieplo"]
    assert isinstance(threshold, ThresholdInput)
    assert threshold.get_actions_of_click("pressed") == [{"action": "output"}]
    assert "threshold_salon_za_cieplo" in bus._event_listeners["sensor"][SENSOR]


async def test_reregistering_drops_the_old_listener():
    registrar, bus, _ = _registrar()
    inputs: dict = {}
    registrar.register_thresholds(inputs, _config())
    registrar.unregister_thresholds(inputs)
    assert inputs == {}
    assert SENSOR not in bus._event_listeners["sensor"]
    registrar.register_thresholds(inputs, _config(sensor_id="adc_tank"))
    assert SENSOR not in bus._event_listeners["sensor"]
    assert "threshold_salon_za_cieplo" in bus._event_listeners["sensor"]["adc_tank"]


async def test_a_remote_inputs_reload_keeps_the_thresholds():
    registrar, bus, _ = _registrar()
    other = MagicMock(spec=RemoteInputBase)
    inputs: dict = {"peer_in01": other}
    registrar.register_thresholds(inputs, _config())
    registrar.unregister_all(inputs)
    assert list(inputs) == ["salon_za_cieplo"]
    registrar.unregister_thresholds(inputs)
    assert inputs == {}


async def test_an_id_already_taken_by_an_input_is_skipped():
    registrar, bus, _ = _registrar()
    taken = object()
    inputs: dict = {"salon_za_cieplo": taken}
    registrar.register_thresholds(inputs, _config())
    assert inputs["salon_za_cieplo"] is taken
    assert SENSOR not in bus._event_listeners["sensor"]


async def test_show_in_ha_publishes_a_binary_sensor():
    registrar, _, discovery = _registrar()
    registrar.register_thresholds({}, _config(show_in_ha=True, area="salon", device_class="heat"))
    discovery.assert_called_once()
    assert {"ha_type": "binary_sensor", "input_id": "salon_za_cieplo", "area": "salon",
            "device_class": "heat"}.items() <= discovery.call_args.kwargs.items()


async def test_threshold_reloads_after_the_outputs_its_actions_target():
    from unittest.mock import AsyncMock

    manager = Manager.__new__(Manager)
    manager._pending_delayed_actions = {}
    manager._reload_reasons = {}
    manager._hardware_errors = []
    manager._reload_lock = asyncio.Lock()
    manager._config_helper = MagicMock()
    for name in ("outputs", "covers", "inputs", "modbus", "sensors", "irrigation", "display", "usage_history", "templates"):
        setattr(manager, name, MagicMock())
    manager.templates.alarms_without.return_value = []
    manager._publish_discovery_for_sections = AsyncMock()
    order: list[str] = []

    def record(section):
        async def reload() -> None:
            order.append(section)
        return reload

    manager._reload_thresholds = record("threshold")
    manager._reload_remote_outputs = record("remote_outputs")
    manager._reload_virtual_switches = record("virtual_switch")
    manager.outputs.reload_outputs = record("output")

    result = await manager.reload_config(reload_sections=["threshold", "virtual_switch", "remote_outputs", "output"])

    assert result["status"] == "success"
    assert order[-1] == "threshold"


# ── saving the section ───────────────────────────────────────────────────


async def test_a_save_checks_threshold_actions_like_a_binary_sensors(monkeypatch):
    from boneio.webui.routes import config_core

    async def stored(_section):
        return []

    async def config():
        return {}

    monkeypatch.setattr(config_core, "_stored_section", stored)
    monkeypatch.setattr(config_core, "current_config", config)
    monkeypatch.setattr(config_core, "_get_app_state", lambda: SimpleNamespace(manager=None))
    monkeypatch.setattr(config_core, "target_check", lambda _manager: lambda _target: False)

    mixed = {"action": "output", "boneio_output": "wentylator", "topic": "t"}
    errors = await config_core._section_errors("threshold", [{"id": "t", "sensor_id": SENSOR, "above": 25,
                                                               "actions": {"pressed": [mixed]}}])
    # The stray field is cleaned, as for any input; the missing output is named.
    assert "topic" not in mixed
    assert errors == ["threshold[0].actions.pressed[0].boneio_output: no output or output group 'wentylator'; one on another device needs a remote_outputs entry first, saved (a proposal counts once approved)"]
