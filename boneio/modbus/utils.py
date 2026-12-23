"""Modbus utility functions and constants."""
from __future__ import annotations

import math
import os


def simulator_enabled() -> bool:
    return bool(os.environ.get("BONEIO_DEV")) and bool(os.environ.get("BONEIO_MODBUS_SIM"))

# What one FC06 register write can carry: a signed or an unsigned 16-bit word.
FC06_MIN = -32768
FC06_MAX = 65535


# Unit 0: every device on the bus obeys a write to it and none answers.
BROADCAST = 0


def fits_register(value: int | float) -> bool:
    """Whether one FC06 write can carry the value."""
    return math.isfinite(value) and FC06_MIN <= int(value) <= FC06_MAX


# Filter operations for sensor value processing
allowed_operations = {"multiply": lambda x, y: x * y if x else x}
