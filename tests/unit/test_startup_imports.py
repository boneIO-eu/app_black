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
