"""Early OLED display for status and error messages.

This module provides standalone OLED functions that work independently
of the main boneIO application. The OLED is initialized as early as
possible so it can display:
- Boot progress messages
- Configuration errors
- Runtime crash information
- Shutdown messages

The early OLED device is later passed to the full DisplayManager
to avoid reinitializing the I2C bus.
"""

from __future__ import annotations

import contextlib
import logging
import textwrap
from typing import Any

_LOGGER = logging.getLogger(__name__)

# Module-level singleton: initialized once, reused everywhere
_early_device: Any | None = None
_fonts: dict[str, Any] | None = None
_taken_over: bool = False  # Set True when DisplayManager takes control
_last_failure: str | None = None  # Drawn under every status of this start


def _get_fonts() -> dict[str, Any] | None:
    """Lazily load fonts for OLED display.

    Returns:
        Dictionary with font objects keyed by size name, or None if
        no font libraries are available (PIL/Pillow not installed).
    """
    global _fonts
    if _fonts is not None:
        return _fonts

    try:
        from boneio.core.utils.font_util import make_font

        _fonts = {
            "big": make_font("DejaVuSans.ttf", 12),
            "small": make_font("DejaVuSans.ttf", 9),
            "extraSmall": make_font("DejaVuSans.ttf", 7),
            "danube": make_font("danube__.ttf", 15, local=True),
        }
    except (OSError, ImportError):
        try:
            from PIL import ImageFont

            _LOGGER.debug("TTF fonts not found, using default PIL fonts")
            _fonts = {
                "big": ImageFont.load_default(),
                "small": ImageFont.load_default(),
                "extraSmall": ImageFont.load_default(),
                "danube": ImageFont.load_default(),
            }
        except ImportError:
            _LOGGER.debug("PIL not available, OLED text rendering disabled")
            return None
    return _fonts


def _wrap(text: str, lines: int) -> list[str]:
    """Text in lines of about the display's width, with dots where it was cut."""
    return textwrap.wrap(text, width=25, max_lines=lines, placeholder="...")


def init_early_oled() -> Any | None:
    """Initialize bare OLED device for startup status messages.

    Creates the I2C connection and SH1106 device early, before the Manager
    or even config validation. This allows displaying boot progress,
    config errors, and crash info on the OLED screen.

    Call this once at the very start of the application.

    Returns:
        sh1106 device instance or None if OLED hardware is not available.
    """
    global _early_device
    if _early_device is not None:
        return _early_device

    try:
        from luma.core.interface.serial import i2c
        from luma.oled.device import sh1106

        serial = i2c(port=2, address=0x3C)
        _early_device = sh1106(serial)
        _LOGGER.debug("Early OLED device initialized for startup messages")
        return _early_device
    except Exception as err:
        _LOGGER.debug("Early OLED init skipped (no hardware): %s", err)
        return None


def get_early_device() -> Any | None:
    """Get the early-initialized OLED device singleton.

    Returns:
        sh1106 device instance or None if not initialized.
    """
    return _early_device


def handoff() -> None:
    """Signal that DisplayManager has taken over the OLED.

    After this call, draw_status/draw_error/draw_config_error become no-ops.
    Only draw_crash still works (safety — must always show fatal errors).
    """
    global _taken_over
    _taken_over = True
    _LOGGER.debug("Early OLED handed off to DisplayManager")


def is_taken_over() -> bool:
    """Check if DisplayManager has taken over the OLED."""
    return _taken_over


def note_last_failure(text: str) -> None:
    """Keep what the last start failed of under the status lines of this one."""
    global _last_failure
    _last_failure = text


def draw_status(message: str, device: Any | None = None) -> None:
    """Draw a startup/status message on the OLED display.

    Shows the boneIO logo at the top and a status line below.

    Args:
        message: Status message to display (max ~20 chars for good readability).
        device: Optional device override; uses singleton if not provided.
    """
    dev = device or _early_device
    if dev is None or _taken_over:
        return
    try:
        from luma.core.render import canvas

        fonts = _get_fonts()
        if fonts is None:
            return
        with canvas(dev) as draw:
            draw.text((3, 3), "bone", font=fonts["danube"], fill=1)
            draw.text((53, 3), "iO", font=fonts["danube"], fill=1)
            draw.text((3, 30), message, font=fonts["small"], fill=1)
            for i, line in enumerate(_wrap(_last_failure or "", 2)):
                draw.text((3, 45 + 9 * i), line, font=fonts["extraSmall"], fill=1)
    except Exception as err:
        _LOGGER.debug("Failed to draw status on OLED: %s", err)


def draw_error(title: str, detail: str, device: Any | None = None) -> None:
    """Draw an error message on the OLED display.

    Shows a warning icon, error title, and up to 4 lines of wrapped detail.
    The screen stays visible until manually cleared or the app restarts.

    Args:
        title: Short error title (e.g., "Config Error", "Runtime Error").
        detail: Detailed error description (will be word-wrapped).
        device: Optional device override; uses singleton if not provided.
    """
    dev = device or _early_device
    if dev is None or _taken_over:
        return
    try:
        from luma.core.render import canvas

        fonts = _get_fonts()
        if fonts is None:
            return

        # Wrap detail text to fit ~25 chars per line
        wrapped = _wrap(detail, 4)

        with canvas(dev) as draw:
            # Warning triangle icon
            draw.polygon([(64, 1), (54, 14), (74, 14)], outline=1)
            draw.text((61, 3), "!", font=fonts["small"], fill=1)

            # Error title
            draw.text((3, 17), title, font=fonts["big"], fill=1)

            # Detail lines
            y = 32
            for line in wrapped:
                draw.text((3, y), line, font=fonts["extraSmall"], fill=1)
                y += 9

    except Exception as err:
        _LOGGER.debug("Failed to draw error on OLED: %s", err)


def draw_config_error(error_message: str, device: Any | None = None) -> None:
    """Draw a configuration error on the OLED display.

    Specialized version of draw_error for config validation failures.

    Args:
        error_message: The configuration error description.
        device: Optional device override; uses singleton if not provided.
    """
    draw_error(
        title="Config Error",
        detail=error_message,
        device=device,
    )


def draw_crash(exception: BaseException, device: Any | None = None) -> None:
    """Draw a crash/runtime error on the OLED display.

    This function ALWAYS works, even after handoff() — crashes must be
    visible to the user regardless of which component owns the screen.

    It also marks the display to survive the exit. Every caller returns 1
    straight after drawing, and luma's atexit hook would otherwise blank
    the panel a moment later - the message was up for about a second, then
    the cabinet showed a black screen until systemd's next start.

    Args:
        exception: The exception that caused the crash.
        device: Optional device override; uses singleton if not provided.
    """
    global _taken_over
    was_taken_over = _taken_over
    _taken_over = False  # Temporarily unlock so draw_error works
    try:
        exc_type = type(exception).__name__
        exc_msg = str(exception) or "Unknown error"
        draw_error(
            title=f"ERROR: {exc_type}",
            detail=exc_msg,
            device=device,
        )
        keep_on_exit(device)
    finally:
        _taken_over = was_taken_over


def draw_recovery(title: str, message: str, url: str | None = None, device: Any | None = None) -> None:
    """Draw the recovery-mode notice, and keep the display awake for it.

    Recovery mode is the one state in which this screen is the only thing
    telling somebody in front of the cabinet what is going on, so this works
    after handoff() like draw_crash does, and turns the panel back on in case
    it was left off. The URL gets a line of its own rather than going through
    the word wrap: at 7 pt an address with its port fits the width, and a
    wrap would break it in the middle.

    Args:
        title: Short title, in the big font.
        message: Text, wrapped to the lines left above the URL.
        url: Address of the web panel, or None when there is none.
        device: Optional device override; uses singleton if not provided.
    """
    dev = device or _early_device
    if dev is None:
        return
    try:
        from luma.core.render import canvas

        fonts = _get_fonts()
        if fonts is None:
            return

        lines = _wrap(message, 3 if url else 4)
        if url:
            lines.append(url)

        # The normal display manager blanks the screen after its sleep
        # timeout; a device left that way would show this on a dark panel.
        with contextlib.suppress(Exception):
            dev.show()

        with canvas(dev) as draw:
            draw.polygon([(64, 1), (54, 14), (74, 14)], outline=1)
            draw.text((61, 3), "!", font=fonts["small"], fill=1)
            draw.text((3, 17), title, font=fonts["big"], fill=1)
            y = 32
            for line in lines:
                draw.text((3, y), line, font=fonts["extraSmall"], fill=1)
                y += 9
    except Exception as err:
        _LOGGER.debug("Failed to draw recovery notice on OLED: %s", err)


def keep_on_exit(device: Any | None = None) -> None:
    """Leave whatever is on the display there when the process exits.

    luma registers an atexit hook that switches the panel off and clears it
    unless the device is marked ``persist``. Right for a clean shutdown, but
    a message drawn just before a deliberate exit - one systemd will follow
    with another start - would otherwise vanish with the process and leave
    the cabinet with a black screen instead of the reason.

    Args:
        device: Optional device override; uses singleton if not provided.
    """
    dev = device or _early_device
    if dev is not None:
        dev.persist = True


def clear_display(device: Any | None = None) -> None:
    """Clear the OLED display (turn all pixels off).

    Args:
        device: Optional device override; uses singleton if not provided.
    """
    dev = device or _early_device
    if dev is None:
        return
    try:
        from luma.core.render import canvas

        with canvas(dev) as draw:
            draw.rectangle([0, 0, 127, 63], outline=0, fill=0)
    except Exception as err:
        _LOGGER.debug("Failed to clear OLED: %s", err)
