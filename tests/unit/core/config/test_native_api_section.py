"""The native_api section: off unless turned on, read once at start-up."""

from __future__ import annotations

from boneio.core.config import ConfigHelper, models
from boneio.core.config.sections import RESTART_REQUIRED_SECTIONS


def test_native_api_is_off_unless_turned_on():
    assert models.load("native_api", {}) == {"enabled": False}
    assert models.load("native_api", {"enabled": True}) == {"enabled": True}


def test_the_helper_carries_the_flag():
    assert ConfigHelper(name="black", serial_override="blk0001").native_api_enabled is False
    assert ConfigHelper(name="black", serial_override="blk0001", native_api_enabled=True).native_api_enabled is True


def test_saving_native_api_asks_for_a_restart():
    assert "native_api" in RESTART_REQUIRED_SECTIONS
