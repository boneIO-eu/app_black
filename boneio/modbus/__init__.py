from __future__ import annotations

from typing import Any

__all__ = ["async_run_modbus_set"]


def __getattr__(name: str) -> Any:
    # Loaded on first use: the helper pulls in every device definition model,
    # and a start that only opens the serial bus would pay for them all.
    if name == "async_run_modbus_set":
        from .cli import async_run_modbus_set

        return async_run_modbus_set
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
