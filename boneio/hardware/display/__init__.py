"""Display hardware components."""

from typing import TYPE_CHECKING, Any

from boneio.hardware.display.early_oled import (
    clear_display,
    draw_config_error,
    draw_crash,
    draw_error,
    draw_status,
    get_early_device,
    handoff,
    init_early_oled,
    is_taken_over,
)

if TYPE_CHECKING:
    from boneio.hardware.display.oled import Oled


def __getattr__(name: str) -> Any:
    # The progress screen needs neither the full display driver nor its
    # state models. Preserve the optional hardware API for DisplayManager.
    if name == "Oled":
        try:
            from boneio.hardware.display.oled import Oled
        except ImportError:
            return None
        return Oled
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "Oled",
    "clear_display",
    "draw_config_error",
    "draw_crash",
    "draw_error",
    "draw_status",
    "get_early_device",
    "handoff",
    "init_early_oled",
    "is_taken_over",
]
