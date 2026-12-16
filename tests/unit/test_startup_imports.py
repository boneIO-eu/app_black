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
