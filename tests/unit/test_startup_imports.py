"""What a start imports before the inputs work: not the stacks only some controllers use."""

from __future__ import annotations

import subprocess
import sys

# Each of these is seconds, or a good part of one, on a controller's CPU, and
# every start pays for it before a single button works.
NOT_BEFORE_INPUTS = ("pymodbus", "boneio.modbus.coordinator", "boneio.modbus.definition", "cryptography.x509")


def test_the_manager_and_runner_import_without_modbus_or_certificate_parsing():
    code = (
        "import sys\n"
        "import boneio.core.manager, boneio.core.messaging, boneio.runner\n"
        f"print(','.join(m for m in {NOT_BEFORE_INPUTS!r} if m in sys.modules))\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ""


def test_the_modbus_cli_helper_still_comes_from_the_package():
    from boneio.modbus import async_run_modbus_set
    from boneio.modbus.cli import async_run_modbus_set as from_cli

    assert async_run_modbus_set is from_cli


def test_run_skips_maintenance_imports():
    # A fresh interpreter avoids inheriting imports from the test suite.
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
from boneio.bonecli import get_arguments
sys.argv = ["boneio", "run", "-dd", "-c", "/tmp/example.yaml", "--mqttusername", "test"]
args = get_arguments()
assert (args.action, args.debug, args.config, args.mqttusername) == ("run", 2, "/tmp/example.yaml", "test")
assert "boneio.core.auth.cli" not in sys.modules
assert "boneio.modbus.client" not in sys.modules
""",
        ],
        check=True,
        timeout=30,
    )


def test_response_models_validate_and_serialize_on_first_use():
    from boneio.models import CoverResponse, InputsResponse, OutputsResponse, StateUpdate

    for model, field in ((CoverResponse, "covers"), (InputsResponse, "inputs"), (OutputsResponse, "outputs")):
        assert model.model_validate({field: []}).model_dump() == {field: []}
    assert set(StateUpdate.model_json_schema()["properties"]) == {"type", "data"}


def test_loading_page_only_reports_complete_local_input_monitoring():
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from boneio.hardware.gpio.input.manager import GpioManager
    from boneio.webui.web_server import _loading_page

    gpio = GpioManager(loop=MagicMock())
    gpio._running = True
    assert not gpio.monitoring_all_inputs
    gpio._inputs = [SimpleNamespace(chip=1), SimpleNamespace(chip=2)]
    gpio._requests = {1: MagicMock()}
    assert not gpio.monitoring_all_inputs
    waiting = _loading_page(gpio.monitoring_all_inputs).decode()
    assert "Monitorowanie wejść" not in waiting
    assert "Local input monitoring" not in waiting
    assert "Panel otworzy się automatycznie." in waiting

    gpio._requests[2] = MagicMock()
    assert gpio.monitoring_all_inputs
    ready = _loading_page(gpio.monitoring_all_inputs).decode()
    assert "Monitorowanie wejść lokalnych jest aktywne." in ready
    assert "Local input monitoring is active." in ready
    assert 'http-equiv="refresh" content="2"' in ready
    gpio._running = False
    assert not gpio.monitoring_all_inputs


def test_idle_serial_bus_does_not_load_drivers_and_first_use_skips_simulator():
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import asyncio
import os
import sys
os.environ.pop("BONEIO_DEV", None)
from boneio.core.manager.modbus import ModbusManager

async def main():
    manager = ModbusManager(object(), [{"id": "test", "port": "uart4"}], [])
    assert manager.bus_ports() == ["uart4"]
    for module in ("pymodbus", "boneio.modbus.client", "boneio.components.irrigation",
                   "boneio.hardware.onewire", "boneio.core.config.models.base"):
        assert module not in sys.modules, module
    client = manager.get_modbus_client()
    assert client is not None
    assert client is manager.get_modbus_client("test")
    assert manager.bus_ids() == ["test"]
    assert "boneio.modbus.simulator" not in sys.modules
    assert "boneio.modbus.definition" not in sys.modules

asyncio.run(main())
""",
        ],
        check=True,
        timeout=60,
    )


def test_config_imports_and_early_display_do_not_build_live_models():
    # Test the ordering in a clean process. The unit test process already
    # imports the manager and WebUI during test collection.
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
from boneio.core.config import load_config_from_file
from boneio.core.events import GracefulExit
from boneio.core.recovery import StartupFailures
from boneio.hardware.display.early_oled import draw_status

assert 'boneio.core.system.host_data' not in sys.modules
assert 'boneio.hardware.display.oled' not in sys.modules
assert 'boneio.models.state' not in sys.modules
assert 'pydantic' not in sys.modules

from boneio.runner import async_run
import asyncio
from boneio.core.events import EventBus
from boneio.models.control import InputEvent, OutputEvent, OutputState
from boneio.components.input import CANInput
from boneio.hardware.gpio.input.base import GpioBaseClass
from boneio.core.system import HostData, HostSensor
from boneio.core.system.host_data import HostData as Data, HostSensor as Sensor
assert (HostData, HostSensor) == (Data, Sensor)
from boneio.hardware.display import Oled
if Oled is not None:
    from boneio.hardware.display.oled import Oled as Driver
    assert Oled is Driver

async def check():
    bus = EventBus(asyncio.get_running_loop())
    received = asyncio.Queue()
    for kind in ("input", "output"):
        bus.add_event_listener(event_type=kind, entity_id="", listener_id="probe", target=received.put_nowait)
    gpio = GpioBaseClass(pin="P8_7", name="Button", input_type="event", actions={}, event_bus=bus)
    edge = CANInput(device_id="edge", sensor_id="1", id="IN_01", name="Contact", actions={}, event_bus=bus)
    out = OutputState(id="O", name="Relay", state="on", type="switch", expander_id=None, pin=None)
    await bus.start()
    gpio.press_callback("single")
    click = await asyncio.wait_for(received.get(), 2)
    assert isinstance(click, InputEvent) and click.click_type == "single" and not click.state.remote
    edge.on_state(True, publish_only=True)
    held = await asyncio.wait_for(received.get(), 2)
    assert held.state.remote and held.publish_only and held.click_type == "pressed"
    edge.on_state(True, publish_only=False)
    edge.on_state(False, publish_only=False)
    release = await asyncio.wait_for(received.get(), 2)
    assert not release.publish_only and release.click_type == "released"
    switch = OutputEvent(entity_id="O", state=out)
    bus.trigger_event(switch)
    assert await asyncio.wait_for(received.get(), 2) is switch
    await bus.stop()
    assert not {"boneio.models.events", "pydantic", "pydantic_core"} & sys.modules.keys()

asyncio.run(check())
""",
        ],
        check=True,
        timeout=60,
    )


def test_live_input_event_still_validates_nested_state_and_clicks():
    import pytest
    from pydantic import ValidationError

    from boneio.models.events import InputEvent
    from boneio.models.state import InputState

    state = dict(name="Input", state="on", type="event", pin="P8_7", timestamp=0, boneio_input="IN_01")
    event = InputEvent.model_validate(dict(entity_id="IN_01", state=state, click_type="single"))
    assert isinstance(event.state, InputState)
    assert event.model_dump()["state"]["remote"] is False
    with pytest.raises(ValidationError):
        InputEvent.model_validate(dict(entity_id="IN_01", state=state, click_type="unknown"))
    with pytest.raises(ValidationError):
        InputEvent.model_validate(dict(entity_id="IN_01", state={}))
