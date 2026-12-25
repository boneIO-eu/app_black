"""A controller without hardware whose entities can be moved between areas.

Its managers are the real ones and so are its outputs, group and cover, on an
MCP23017 that is a recorder: every write to a pin is in ``mcp.mock_calls``.
The inputs are stand-ins of the real classes. Everything announced goes
through the manager's own ``publish_ha_discovery`` to ``send_message``.
"""

from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

mock_gpiod = MagicMock()
sys.modules.setdefault("gpiod", mock_gpiod)
sys.modules.setdefault("gpiod.line", mock_gpiod.line)

from boneio.components.input import GpioEventButton, GpioInputBinarySensor  # noqa: E402
from boneio.core.config.config_helper import ConfigHelper  # noqa: E402
from boneio.core.manager.covers import CoverManager  # noqa: E402
from boneio.core.manager.facade_sun import FacadeSun  # noqa: E402
from boneio.core.manager.inputs import InputManager  # noqa: E402
from boneio.core.manager.manager import Manager  # noqa: E402
from boneio.core.manager.outputs import OutputManager  # noqa: E402
from boneio.core.manager.sensors import SensorManager  # noqa: E402
from boneio.core.messaging.dispatch import PRIVATE_META_KEY  # noqa: E402

AREAS = [{"id": "salon", "name": "Salon"}, {"id": "kuchnia", "name": "Kuchnia"}]
OUTPUTS = [
    {"id": "out1", "name": "Lamp", "kind": "mcp", "mcp_id": "mcp1", "pin": 0, "output_type": "light",
     "area": "salon", "adjustable_duration": True},
    {"id": "out2", "name": "Fan", "kind": "mcp", "mcp_id": "mcp1", "pin": 1, "output_type": "switch",
     "area": "salon"},
    {"id": "up", "kind": "mcp", "mcp_id": "mcp1", "pin": 2, "output_type": "cover"},
    {"id": "down", "kind": "mcp", "mcp_id": "mcp1", "pin": 3, "output_type": "cover"},
]
GROUPS = [{"id": "grupa", "name": "Both", "outputs": ["out1", "out2"], "area": "salon"}]
COVERS = [{"id": "roleta", "name": "Blind", "open_relay": "up", "close_relay": "down", "open_time": "10s",
           "close_time": "10s", "restore_state": False, "area": "salon", "facade_azimuth": 90}]
#: (id, kind, area): an event and a binary sensor, both in an area of their own.
INPUTS = [("btn", GpioEventButton, "salon"), ("door", GpioInputBinarySensor, "salon")]
#: Energy sensors on out1: one in the output's area, one in an area of its own.
ENERGY = [("ves1", "_same_as_output_"), ("ves2", "kuchnia")]


def _input(input_id: str, kind: type, area: str | None) -> MagicMock:
    device = MagicMock(spec=kind)
    device.id = input_id
    device.name = input_id.title()
    device.area = area
    device.show_in_ha = True
    device.device_class = None
    device.mqtt_sequences = None
    device._detector = SimpleNamespace(_enable_triple_click=False)
    return device


async def build(child_devices: bool = False, serial: str = "blk0001") -> SimpleNamespace:
    """A controller with every kind of entity an area moves, set up and announced.

    ``sent`` holds every ``(topic, payload)`` sent since, ``mcp`` the
    expander; both start empty.
    """
    helper = ConfigHelper(name="black", serial_override=serial, ha_child_devices=child_devices)
    helper.set_areas(AREAS)
    sent: list[tuple[str, Any]] = []
    mgr = Manager.__new__(Manager)
    mgr._config_helper = helper
    mgr._topic_prefix = helper.topic_prefix
    mgr._reload_lock = asyncio.Lock()
    mgr._message_bus = MagicMock()
    mgr._event_bus = MagicMock()
    mgr._state_manager = MagicMock(get=lambda attr_type=None, attr=None, default_value=None: default_value)
    mgr._loop = MagicMock(create_task=lambda coro, **_: coro.close())
    mgr.send_message = lambda topic, payload, retain=False, **_: sent.append((topic, payload))
    mgr.append_task = MagicMock()
    mgr.sun = SimpleNamespace(configured=True)

    mcp = MagicMock()
    outputs = OutputManager.__new__(OutputManager)
    outputs._manager = mgr
    outputs._outputs = {}
    outputs._configured_output_groups = {}
    outputs._ha_topics = set()
    outputs._interlock_manager = MagicMock()
    outputs._mcp = {"mcp1": mcp}
    outputs._pcf = {}
    outputs._pca = {}
    outputs.grouped_outputs_by_expander = {"mcp1": {}}
    mgr.outputs = outputs
    outputs._initialize_outputs(relay_pins=[dict(o) for o in OUTPUTS])
    outputs._outputs_group = [dict(g) for g in GROUPS]
    outputs._configure_output_groups()

    mgr.covers = CoverManager(mgr, [dict(c) for c in COVERS])
    mgr.facade_sun = FacadeSun(mgr)
    mgr.facade_sun.publish_discovery()

    inputs = InputManager.__new__(InputManager)
    inputs._manager = mgr
    inputs._inputs = {input_id: _input(input_id, kind, area) for input_id, kind, area in INPUTS}
    mgr.inputs = inputs

    sensors = SensorManager.__new__(SensorManager)
    sensors._manager = mgr
    for name in ("_temp_sensors", "_ina219_sensors", "_ina226_sensors", "_system_sensors", "_sun_sensors",
                 "_dallas_sensors", "_adc_sensors"):
        setattr(sensors, name, [])
    sensors._virtual_energy_sensors = [
        SimpleNamespace(id=sensor_id, name=sensor_id.upper(), _sensor_type="power", area=area, output_id="out1",
                        rebind_output=lambda resolve: None)
        for sensor_id, area in ENERGY
    ]
    mgr.sensors = sensors

    await announce_all(mgr)
    sent.clear()
    mcp.reset_mock()
    return SimpleNamespace(mgr=mgr, helper=helper, sent=sent, mcp=mcp)


async def announce_all(mgr: Manager) -> None:
    """What a full discovery of these managers announces."""
    await mgr.outputs.send_ha_autodiscovery()
    await mgr.covers.send_ha_autodiscovery()
    mgr.facade_sun.publish_discovery()
    await mgr.inputs.send_ha_autodiscovery()
    await mgr.sensors.send_ha_autodiscovery()


async def full_discovery(ctl: SimpleNamespace) -> dict[str, Any]:
    """topic -> payload of a full discovery now, without touching ``ctl.sent``."""
    before = len(ctl.sent)
    await announce_all(ctl.mgr)
    announced = dict(ctl.sent[before:])
    del ctl.sent[before:]
    return announced


def meta(payload: Any) -> tuple[Any, Any]:
    """(source, config id) a discovery payload carries."""
    data = payload.get(PRIVATE_META_KEY, {}) if isinstance(payload, dict) else {}
    return data.get("source"), data.get("id")
