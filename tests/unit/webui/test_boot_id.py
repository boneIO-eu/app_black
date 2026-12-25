"""How an open page tells a restart of the controller from a network that was gone."""

from __future__ import annotations

import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

from boneio.webui.routes import system


async def test_init_gives_one_id_for_as_long_as_the_application_runs():
    request = SimpleNamespace(state=SimpleNamespace(), headers={})
    helper = MagicMock(serial_number="blk000001")
    first, second = [(await system.get_init(request, helper))["boot_id"] for _ in range(2)]
    assert first and first == second

    again = subprocess.run([sys.executable, "-c", "from boneio.webui.routes import system; print(system.BOOT_ID)"],
                           capture_output=True, text=True, check=True).stdout.strip()
    assert again and again != first
