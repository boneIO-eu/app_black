"""OLED Display driver using I2C."""

import asyncio
import contextlib
import logging
import subprocess
import threading
import time
from collections.abc import Callable
from datetime import timedelta
from itertools import cycle
from typing import TYPE_CHECKING

from luma.core.error import DeviceNotFoundError
from luma.core.interface.serial import i2c
from luma.core.render import canvas
from luma.oled.device import sh1106
from PIL import Image, ImageDraw
from PIL.ImageDraw import ImageDraw as ImageDrawType

from boneio.const import LONG, SINGLE, UPTIME, WHITE
from boneio.core.events import EventBus, async_track_point_in_time, utcnow
from boneio.core.system import HostData
from boneio.core.utils.font_util import make_font
from boneio.core.utils.timeperiod import TimePeriod
from boneio.exceptions import I2CError
from boneio.models.control import InputState, OutputState

if TYPE_CHECKING:
    from boneio.hardware.i2c.bus import SMBus2I2C

_LOGGER = logging.getLogger(__name__)


class _DeferredDisplay:
    """A luma device whose frame transfer happens on its own thread.

    Drawing a screen is cheap — a 128x64 PIL image — but handing it to the
    panel is an I2C transfer of about a kilobyte that first waits for the bus
    lock shared with the relay expanders and every I2C sensor. That transfer
    used to run on the event loop, and the screens that redraw on output and
    input events run it straight from the event bus worker: every relay that
    switched put a kilobyte of I2C in front of the GPIO reader.

    Everything except ``display()`` is forwarded to the real device, so the
    drawing code is unchanged and still builds its image on the caller's
    thread. ``display()`` only hands the finished image over and returns.

    Frames are coalesced rather than queued. A screen is a snapshot of current
    state, so when several arrive while the panel is busy only the newest is
    worth sending — a burst of output events leaves one redraw behind it, not
    a backlog to work through.
    """

    def __init__(self, device) -> None:
        """Wrap `device` and start its transfer thread.

        Args:
            device: The luma device to forward to.
        """
        self._device = device
        self._pending = None
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stopping = threading.Event()
        self._idle = threading.Event()
        self._idle.set()
        self._thread = threading.Thread(
            target=self._run, name="oled-display", daemon=True
        )
        self._thread.start()

    def __getattr__(self, name):
        """Forward anything this wrapper does not define to the real device."""
        return getattr(self._device, name)

    def display(self, image) -> None:
        """Queue `image` for transfer, replacing any frame not yet sent."""
        with self._lock:
            self._pending = image
            # Cleared under the lock, and set again only while the lock is held
            # and nothing is pending — otherwise a frame handed over just as the
            # thread finished the previous one could be marked idle while still
            # unsent, and flush() would return before the panel had it.
            self._idle.clear()
        self._wake.set()

    def _run(self) -> None:
        """Transfer frames until stopped."""
        while True:
            self._wake.wait()
            self._wake.clear()
            if self._stopping.is_set():
                return
            while True:
                with self._lock:
                    image, self._pending = self._pending, None
                    if image is None:
                        self._idle.set()
                        break
                try:
                    self._device.display(image)
                except Exception as err:  # noqa: BLE001 - the panel is cosmetic
                    _LOGGER.error("Failed to send a frame to the OLED: %s", err)

    def flush(self, timeout: float = 2.0) -> bool:
        """Wait for the queued frame to reach the panel.

        Used where the picture has to be on screen before the next step —
        the goodbye screen before the machine powers off.

        Args:
            timeout: Seconds to wait.

        Returns:
            True if nothing is left to send.
        """
        return self._idle.wait(timeout)

    def stop(self, timeout: float = 2.0) -> None:
        """Send whatever is queued, then end the thread."""
        self.flush(timeout)
        self._stopping.set()
        self._wake.set()
        self._thread.join(timeout)


# Try to use TTF fonts, fallback to default PIL fonts if not available
try:
    fonts = {
        "big": make_font("DejaVuSans.ttf", 12),
        "small": make_font("DejaVuSans.ttf", 9),
        "extraSmall": make_font("DejaVuSans.ttf", 7),
        "danube": make_font("danube__.ttf", 15, local=True),
    }
except OSError:
    # Fallback to default PIL fonts if TTF fonts are not available
    from PIL import ImageFont

    _LOGGER.warning("TTF fonts not found, using default PIL fonts")
    fonts = {
        "big": ImageFont.load_default(),
        "small": ImageFont.load_default(),
        "extraSmall": ImageFont.load_default(),
        "danube": ImageFont.load_default(),
    }

# Screen layout constants
START_ROW = 17

#: Pseudo-screen for a notice that needs somebody at the device, such as the
#: first administrator not created yet. Never part of ``oled.screens``.
NOTICE = "notice"
#: How often the condition behind a notice is checked again.
NOTICE_RECHECK_S = 5.0
#: Idle time after which a display showing a normal screen goes back to the
#: notice, in place of going to sleep.
NOTICE_RETURN_S = 60.0
#: How long the text of a notice stays in one place. It may stand for weeks on
#: a display that does not sleep then, and a pixel lit all that time burns in.
NOTICE_MOVE_S = 60.0
UPTIME_ROWS = list(range(22, 60, 10))
OUTPUT_ROWS = list(range(14, 60, 6))
INPUT_ROWS = list(range(12, 60, 6))
OUTPUT_COLS = range(0, 113, 56)
INPUT_COLS = range(0, 113, 30)


def shorten_name(name: str) -> str:
    """Shorten name for display."""
    if len(name) > 6:
        return f"{name[:4]}{name[-2:]}"
    return name


def _split_to_width(draw: ImageDrawType, line: str, font, width: int) -> list[str]:
    """Break a line too wide for the panel, after a ``.``, ``:`` or ``/``.

    For addresses: a cloud name with its port is wider than 128 px at 7 pt,
    and cut at the edge it loses the port, which is the part nobody can guess.

    Args:
        draw: Canvas the line is drawn on, for measuring.
        line: The text.
        font: Font it is drawn in.
        width: Pixels available.

    Returns:
        The line, or its pieces.
    """
    out: list[str] = []
    while line and draw.textlength(line, font=font) > width:
        cut = max(
            (i + 1 for i, ch in enumerate(line) if ch in ".:/" and draw.textlength(line[: i + 1], font=font) <= width),
            default=0,
        )
        if cut == 0:
            break
        out.append(line[:cut])
        line = line[cut:]
    out.append(line)
    return out


class Oled:
    """OLED Display driver for SH1106 I2C display."""

    def __init__(
        self,
        host_data: HostData,
        grouped_outputs_by_expander: list[str],
        sleep_timeout: TimePeriod,
        screen_order: list[str],
        input_groups: list[str],
        event_bus: EventBus,
        i2c_bus: "SMBus2I2C | None" = None,
        device: "sh1106 | None" = None,
    ):
        """Initialize OLED display.

        Args:
            host_data: Host system data
            grouped_outputs_by_expander: List of grouped output names
            sleep_timeout: Sleep timeout period
            screen_order: Configured screen order (placeholders already replaced)
            input_groups: List of input group names
            event_bus: Event bus for handling events
            i2c_bus: I2C bus instance (optional, will create if not provided)
            device: Pre-initialized sh1106 device (optional, avoids duplicate I2C init)
        """
        self._host_data: HostData = host_data
        self._grouped_outputs_by_expander = grouped_outputs_by_expander
        self._event_bus = event_bus

        # Screen order is already configured by DisplayManager
        self._screen_order = screen_order
        self._input_groups = input_groups
        _LOGGER.debug("OLED initialized with screen order: %s", self._screen_order)

        self._current_screen = self._screen_order[0] if self._screen_order else UPTIME
        self._screen_cycle = cycle(self._screen_order) if self._screen_order else cycle([UPTIME])
        # Skip the first element so that next() shows the second screen on first click
        next(self._screen_cycle)
        self._sleep = False
        self._cancel_sleep_handle = None
        self._sleep_timeout = sleep_timeout

        # A notice shown ahead of the configured screens; see show_notice().
        self._notice: tuple[str, list[str]] | None = None
        self._notice_needed: Callable[[], bool] | None = None
        self._notice_lines_fn: Callable[[], list[str]] | None = None
        self._notice_check_handle: asyncio.TimerHandle | None = None
        self._notice_place = (0, 0)
        #: Called when a notice was cleared, for what waits for its place.
        self.on_notice_cleared: Callable[[], None] | None = None

        # Shutdown confirmation state machine
        # States: None -> "wait_release" -> "confirm" -> "progress" -> shutdown
        # - Long press held 2s+ → show confirm screen, enter "wait_release"
        # - Release after first long → enter "confirm" (waiting for second long)
        # - Second long press → enter "progress" with filling progress bar
        # - Hold 3s → execute shutdown
        # - Single click or 30s timeout → cancel
        self._shutdown_state: str | None = None
        self._shutdown_cancel_handle = None
        # Timer to detect button release (no LONG event for 300ms = released)
        self._shutdown_release_timer: asyncio.TimerHandle | None = None
        # Last seen long press duration — used to detect new press cycle (duration resets)
        self._shutdown_last_long_duration: float = 0.0
        # Duration (seconds) the user must hold the button to confirm shutdown
        self._shutdown_hold_duration: float = 3.0
        # Timeout (seconds) to cancel shutdown confirmation if no action
        self._shutdown_confirm_timeout: float = 30.0
        # Minimum long press duration (seconds) before shutdown flow starts
        self._shutdown_long_press_threshold: float = 2.0

        # Initialize I2C display (reuse early device if provided)
        if device is not None:
            self._device = _DeferredDisplay(device)
            _LOGGER.debug("OLED display reusing early-initialized device")
        else:
            try:
                serial = i2c(port=2, address=0x3C)
                self._device = _DeferredDisplay(sh1106(serial))
                _LOGGER.debug("OLED display initialized successfully")
            except (DeviceNotFoundError, OSError) as err:
                raise I2CError(f"OLED display not found: {err}") from err

        # Subscribe to OLED button events
        self._event_bus.add_event_listener(
            event_type="input",
            entity_id="oled_button",
            listener_id="oled_button_handler",
            target=self._handle_button_press,
        )

    async def _output_callback(self, event: OutputState) -> None:
        """Callback for output events."""
        if self._grouped_outputs_by_expander and self._current_screen in self._grouped_outputs_by_expander:
            self._update_display()

    async def _standard_callback(self, event: dict) -> None:
        """Callback for standard events."""
        self._update_display()

    async def _input_callback(self, event: InputState) -> None:
        """Callback for input events."""
        if self._input_groups and self._current_screen in self._input_groups:
            self._update_display()

    def _draw_output(self, data: dict, draw: ImageDrawType) -> None:
        """Draw outputs of GPIO/MCP relays."""
        cols = cycle(OUTPUT_COLS)
        draw.text(
            (1, 1),
            f"Relay {self._current_screen}",
            font=fonts["small"],
            fill=WHITE,
        )
        i = 0
        j = next(cols)
        for k in data.values():
            if len(OUTPUT_ROWS) == i:
                j = next(cols)
                i = 0
            draw.text(
                (j, OUTPUT_ROWS[i]),
                f"{shorten_name(k['name'])} {k['state']}",
                font=fonts["extraSmall"],
                fill=WHITE,
            )
            i += 1

    def _draw_input(self, data: dict, draw: ImageDrawType) -> None:
        """Draw inputs of boneIO Black."""
        cols = cycle(INPUT_COLS)
        draw.text(
            (1, 1),
            f"{self._current_screen}",
            font=fonts["small"],
            fill=WHITE,
        )
        i = 0
        j = next(cols)
        for k in data.values():
            if len(INPUT_ROWS) == i:
                j = next(cols)
                i = 0
            draw.text(
                (j, INPUT_ROWS[i]),
                f"{shorten_name(k['name'])} {k['state']}",
                font=fonts["extraSmall"],
                fill=WHITE,
            )
            i += 1

    def _draw_qr_code(self, url: str) -> None:
        """Draw QR code on the OLED display."""
        if not url:
            return

        # Imported here rather than at module level: qrcode costs 0.38 s to
        # import on an AM335x and is only needed for this one screen, which the
        # user has to navigate to. At module level it was paid on every startup,
        # pulled in via early_oled -> display -> oled.
        import qrcode

        # Create QR code with box_size 2 and scale down later
        qr = qrcode.QRCode(version=1, box_size=2, border=1)
        qr.add_data(url)
        qr.make(fit=True)

        # Create QR code image
        # For mode "1", colors must be int: 0=black, 1=white
        qr_image = qr.make_image(fill_color="white", back_color="black", mode="1")
        qr_image = qr_image.convert("1")  # type: ignore

        # Create a blank image with OLED dimensions
        display_image = Image.new("1", (128, 64), 0)  # Mode 1, size 128x64, black background
        draw = ImageDraw.Draw(display_image)

        # Add title text on the left side
        draw.text((2, 2), "Scan to", font=fonts["small"], fill=WHITE)
        draw.text((2, 12), "access", font=fonts["small"], fill=WHITE)
        draw.text((2, 22), "webui", font=fonts["small"], fill=WHITE)

        # Calculate position to align QR code to right and center vertically
        qr_size = qr_image.size if hasattr(qr_image, "size") else (32, 32)  # Default size  # type: ignore
        x = 128 - qr_size[0] - 2  # Align to right with 2 pixels padding
        y = (64 - qr_size[1]) // 2  # Center vertically

        # Paste QR code onto center of display image
        # Use bounding box format: (left, top, right, bottom)
        try:
            display_image.paste(qr_image, (x, y, x + qr_size[0], y + qr_size[1]))  # type: ignore
        except Exception as e:
            _LOGGER.error(f"Failed to paste QR code: {e}")
            return

        # Display the centered QR code
        self._device.display(display_image)

    async def _handle_button_press(self, event) -> None:
        """Handle button press event from input.

        Supports shutdown flow via long press:
        1. Long press held for 2s+ → show confirmation screen
        2. User releases button → state moves to "confirm"
        3. Second long press (held 3s) → progress bar fills, then shutdown
        4. Any single click or 30s timeout → cancel shutdown

        The detector emits periodic LONG events (every 200ms) with growing
        duration while the button is held. A new press cycle is detected
        when duration resets (new duration < last tracked duration).

        Args:
            event: InputEvent from EventBus with click_type and duration
        """
        click_type = getattr(event, "click_type", None)
        duration = getattr(event, "duration", None) or 0.0

        _LOGGER.debug(
            "OLED button event: click_type=%s, duration=%.2f, shutdown_state=%s",
            click_type,
            duration,
            self._shutdown_state,
        )

        # --- Shutdown state machine ---

        if self._shutdown_state == "wait_release":
            # Absorb periodic LONG events from the first long press.
            # Detector does NOT emit SINGLE after long press release.
            # Detect release via timer: each LONG resets a 300ms timer.
            # When no more LONG events arrive, timer fires → "confirm".
            if click_type == LONG:
                self._shutdown_last_long_duration = duration
                # Reset release-detection timer
                self._reset_release_timer()
                return
            elif click_type == SINGLE:
                # Shouldn't happen after long, but handle gracefully
                self._cancel_release_timer()
                self._shutdown_state = "confirm"
                self._shutdown_last_long_duration = 0.0
                return
            # Ignore other events
            return

        if self._shutdown_state == "confirm":
            if click_type == LONG:
                # Second long press — enter progress mode
                # The detector tells no release after a long press, only the time does.
                self._shutdown_state = "progress"
                self._start_shutdown_timeout()
                self._shutdown_last_long_duration = duration
                self._draw_shutdown_progress(duration)
                if duration >= self._shutdown_hold_duration:
                    await self._execute_shutdown()
                return
            elif click_type == SINGLE:
                # Single click cancels shutdown confirmation
                self._cancel_shutdown()
                return
            # Ignore other events during confirm
            return

        if self._shutdown_state == "progress":
            if click_type == LONG:
                if duration < self._shutdown_last_long_duration:
                    # Duration reset — user released and pressed again, cancel
                    self._cancel_shutdown()
                    return
                # Still holding — update progress bar
                self._shutdown_last_long_duration = duration
                self._draw_shutdown_progress(duration)
                if duration >= self._shutdown_hold_duration:
                    await self._execute_shutdown()
                return
            else:
                # Released (single) or other — cancel
                self._cancel_shutdown()
                return

        # --- Normal mode ---
        if self._sleep:
            self.wake_up()
            return

        if click_type == LONG and duration >= self._shutdown_long_press_threshold:
            # Long press held beyond threshold — show confirmation, enter wait_release
            self._shutdown_state = "wait_release"
            self._shutdown_last_long_duration = duration
            self._draw_shutdown_confirm()
            self._start_shutdown_timeout()
            self._reset_release_timer()
            return

        if click_type == SINGLE:
            self._next_screen()

    def _next_screen(self) -> None:
        """Switch to next screen."""
        # Remove old listeners before switching screen (only if exists)
        with contextlib.suppress(KeyError):
            self._event_bus.remove_event_listener(listener_id=f"oled_{self._current_screen}")
        self._current_screen = next(self._screen_cycle)
        self.render_display()

    # --- Shutdown helper methods ---

    def _draw_shutdown_confirm(self) -> None:
        """Draw shutdown confirmation screen on OLED.

        Shows a warning message asking the user to hold the button
        for 5 seconds to confirm system shutdown.
        """
        with canvas(self._device) as draw:
            # Warning triangle
            draw.polygon([(64, 2), (54, 18), (74, 18)], outline=WHITE)
            draw.text((61, 5), "!", font=fonts["small"], fill=WHITE)
            # Message
            draw.text((10, 24), "Shutdown system?", font=fonts["small"], fill=WHITE)
            draw.text((4, 38), "Hold button 3s to confirm", font=fonts["extraSmall"], fill=WHITE)
            draw.text((8, 52), "Click to cancel (30s)", font=fonts["extraSmall"], fill=WHITE)

    def _draw_shutdown_progress(self, duration: float) -> None:
        """Draw shutdown progress bar on OLED.

        Shows a progress bar that fills proportionally to how long
        the user has been holding the button vs the required duration.

        Args:
            duration: How long the button has been held (seconds)
        """
        progress = min(duration / self._shutdown_hold_duration, 1.0)
        bar_x, bar_y = 10, 34
        bar_w, bar_h = 108, 14
        fill_w = int(bar_w * progress)

        with canvas(self._device) as draw:
            draw.text((20, 4), "Shutting down...", font=fonts["small"], fill=WHITE)
            draw.text((28, 18), f"{int(progress * 100)}%", font=fonts["small"], fill=WHITE)
            # Progress bar outline
            draw.rectangle([bar_x, bar_y, bar_x + bar_w, bar_y + bar_h], outline=WHITE)
            # Progress bar fill
            if fill_w > 0:
                draw.rectangle([bar_x + 1, bar_y + 1, bar_x + fill_w - 1, bar_y + bar_h - 1], fill=WHITE)
            draw.text((22, 54), "Release to cancel", font=fonts["extraSmall"], fill=WHITE)

    def _start_shutdown_timeout(self) -> None:
        """Start the timeout that cancels the shutdown question, or a second hold that was let go.

        If the user doesn't interact within the timeout period,
        the shutdown flow is cancelled and the normal screen is restored.
        """
        self._cancel_shutdown_timeout()
        loop = self._event_bus._loop

        def _timeout_callback() -> None:
            """Cancel shutdown after timeout expires."""
            _LOGGER.info("Shutdown confirmation timed out, cancelling")
            self._shutdown_state = None
            self._shutdown_cancel_handle = None
            self.render_display()

        self._shutdown_cancel_handle = loop.call_later(self._shutdown_confirm_timeout, _timeout_callback)

    def _cancel_shutdown_timeout(self) -> None:
        """Cancel the pending shutdown timeout timer."""
        if self._shutdown_cancel_handle is not None:
            self._shutdown_cancel_handle.cancel()
            self._shutdown_cancel_handle = None

    def _reset_release_timer(self) -> None:
        """Reset the 300ms release-detection timer.

        Called on each periodic LONG event during wait_release state.
        If no more LONG events arrive within 300ms, the timer fires
        and transitions to 'confirm' state (button was released).
        """
        self._cancel_release_timer()
        loop = self._event_bus._loop

        def _on_release_detected() -> None:
            """No LONG event for 300ms — button was released."""
            self._shutdown_release_timer = None
            if self._shutdown_state == "wait_release":
                _LOGGER.debug("OLED button release detected (no LONG for 300ms)")
                self._shutdown_state = "confirm"
                self._shutdown_last_long_duration = 0.0
                # Timeout already running from first long press

        self._shutdown_release_timer = loop.call_later(0.3, _on_release_detected)

    def _cancel_release_timer(self) -> None:
        """Cancel the pending release-detection timer."""
        if self._shutdown_release_timer is not None:
            self._shutdown_release_timer.cancel()
            self._shutdown_release_timer = None

    def _cancel_shutdown(self) -> None:
        """Cancel the shutdown flow and return to normal display.

        Resets the shutdown state machine and restores the current screen.
        """
        _LOGGER.info("Shutdown cancelled by user")
        self._cancel_shutdown_timeout()
        self._cancel_release_timer()
        self._shutdown_state = None
        self._shutdown_last_long_duration = 0.0
        self.render_display()

    async def _execute_shutdown(self) -> None:
        """Execute system shutdown.

        Draws a final 'Goodbye' message on the OLED, then runs
        'sudo shutdown -h now' to power off the device.
        """
        _LOGGER.warning("System shutdown initiated from OLED button")
        self._shutdown_state = None
        self._shutdown_last_long_duration = 0.0
        self._cancel_shutdown_timeout()

        # Draw goodbye screen
        with canvas(self._device) as draw:
            draw.text((20, 10), "Goodbye!", font=fonts["big"], fill=WHITE)
            draw.text((15, 35), "System shutting down...", font=fonts["extraSmall"], fill=WHITE)

        # On the panel before the machine goes down, not merely queued.
        self._device.flush()

        # Small delay so the user sees the message
        await asyncio.sleep(1)

        try:
            subprocess.run(
                ["sudo", "shutdown", "-h", "now"],
                check=True,
                capture_output=True,
                text=True,
            )
        except subprocess.CalledProcessError as e:
            _LOGGER.error("Failed to shutdown device: %s", e.stderr)
            # Show error on OLED and return to normal
            with canvas(self._device) as draw:
                draw.text((10, 20), "Shutdown failed!", font=fonts["small"], fill=WHITE)
                draw.text((10, 40), str(e.stderr)[:20], font=fonts["extraSmall"], fill=WHITE)
            await asyncio.sleep(3)
            self.render_display()
        except Exception as e:
            _LOGGER.error("Error shutting down device: %s", e)
            self.render_display()

    # --- Notice ---

    def show_notice(
        self, title: str, lines: Callable[[], list[str]], still_needed: Callable[[], bool]
    ) -> None:
        """Put a notice first on the display and keep the display awake for it.

        For a state nobody can fix without walking up to a browser — a device
        with no administrator yet refuses its API, and a headless controller
        has no other way of saying so. While the notice stands the display
        does not sleep: the button still leafs through the configured screens,
        and after a minute without a press the display comes back to the
        notice. ``still_needed`` is asked every few seconds, so the notice
        goes by itself however the state was fixed — the wizard, the accounts
        CLI, a restored backup.

        Args:
            title: Short title, in the big font.
            lines: Returns the lines below it; asked again at every check, so
                an address that was not known at boot (DHCP still running)
                appears once it is.
            still_needed: Returns False once the notice can go.
        """
        self._notice = (title, self._notice_lines(lines))
        self._notice_lines_fn = lines
        self._notice_needed = still_needed
        self._sleep = False
        self._show(NOTICE)
        self._schedule_notice_check()

    def clear_notice(self) -> None:
        """Take the notice down and go back to the configured screens."""
        if self._notice_check_handle is not None:
            self._notice_check_handle.cancel()
            self._notice_check_handle = None
        if self._notice is None:
            return
        self._notice = None
        self._notice_needed = None
        self._notice_lines_fn = None
        if self._current_screen == NOTICE:
            self._show(self.first_screen())
        if self.on_notice_cleared is not None:
            self.on_notice_cleared()

    @property
    def notice(self) -> tuple[str, list[str]] | None:
        """The notice being shown, as (title, lines), or None."""
        return self._notice

    def first_screen(self) -> str:
        """The screen the display starts on: the notice, if there is one."""
        if self._notice is not None:
            return NOTICE
        return self._screen_order[0] if self._screen_order else UPTIME

    def _show(self, screen: str) -> None:
        with contextlib.suppress(KeyError):
            self._event_bus.remove_event_listener(listener_id=f"oled_{self._current_screen}")
        self._current_screen = screen
        self.render_display()

    def _schedule_notice_check(self) -> None:
        if self._notice_check_handle is not None:
            self._notice_check_handle.cancel()
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._notice_check_handle = None
            return
        self._notice_check_handle = loop.call_later(NOTICE_RECHECK_S, self._check_notice)

    def _check_notice(self) -> None:
        self._notice_check_handle = None
        if self._notice is None or self._notice_needed is None:
            return
        try:
            needed = self._notice_needed()
        except Exception as err:  # noqa: BLE001 - keep the notice, say why
            _LOGGER.debug("Could not check the OLED notice: %s", err)
            needed = True
        if needed:
            if self._notice_lines_fn is not None:
                lines = self._notice_lines(self._notice_lines_fn)
                if lines != self._notice[1] or self._notice_place != self._place_now():
                    self._notice = (self._notice[0], lines)
                    if self._current_screen == NOTICE and not self._sleep:
                        self.render_display()
            self._schedule_notice_check()
        else:
            _LOGGER.info("OLED notice no longer needed, back to the configured screens")
            self.clear_notice()

    @staticmethod
    def _place_now() -> tuple[int, int]:
        """How far a notice is moved, left and down: four places in turn, wider apart than a stroke."""
        step = int(time.monotonic() // NOTICE_MOVE_S) % 4
        return (step % 2) * 2, step // 2 * 2

    @staticmethod
    def _notice_lines(lines: Callable[[], list[str]]) -> list[str]:
        try:
            return list(lines())
        except Exception as err:  # noqa: BLE001 - a notice without lines still says enough
            _LOGGER.debug("Could not build the OLED notice lines: %s", err)
            return []

    def _draw_notice(self) -> None:
        """Title where every screen has it, then up to four lines.

        No warning sign as on the recovery notice: its row is needed, since a
        cloud address with its port takes two lines.
        """
        if self._notice is None:
            return
        title, lines = self._notice
        left, down = self._notice_place = self._place_now()
        with canvas(self._device) as draw:
            draw.text((3 - left, 1 + down), title, font=fonts["big"], fill=WHITE)
            y = START_ROW + down
            wrapped: list[str] = []
            for line in lines:
                wrapped.extend(_split_to_width(draw, line, fonts["extraSmall"], 124))
            for line in wrapped[:4]:
                draw.text((3 - left, y), line, font=fonts["extraSmall"], fill=WHITE)
                y += 11

    def render_display(self) -> None:
        """Render display - main method that decides what to display."""

        if self._shutdown_state is not None:
            return  # the shutdown question stays; what is due is drawn once it is over

        if self._current_screen == NOTICE:
            if self._notice is not None:
                self._draw_notice()
                # Awake for as long as it is shown.
                if self._cancel_sleep_handle:
                    self._cancel_sleep_handle()
                    self._cancel_sleep_handle = None
                return
            self._current_screen = self.first_screen()

        data = self._host_data.get(self._current_screen)
        if data:
            if self._current_screen == "web":
                self._draw_qr_code(url=str(data))
            elif isinstance(data, dict):
                with canvas(self._device) as draw:
                    if self._grouped_outputs_by_expander and self._current_screen in self._grouped_outputs_by_expander:
                        self._draw_output(data, draw)
                        for id in data:
                            self._event_bus.add_event_listener(
                                event_type="output",
                                entity_id=id,
                                listener_id=f"oled_{self._current_screen}",
                                target=self._output_callback,
                            )
                    elif self._current_screen == UPTIME:
                        self._draw_uptime(draw)
                        self._event_bus.add_event_listener(
                            event_type="host",
                            entity_id=f"{self._current_screen}_hoststats",
                            listener_id=f"oled_{self._current_screen}",
                            target=self._standard_callback,
                        )
                    elif self._input_groups and self._current_screen in self._input_groups:
                        self._draw_input(data, draw)
                        for id in data:
                            self._event_bus.add_event_listener(
                                event_type="input",
                                entity_id=id,
                                listener_id=f"oled_{self._current_screen}",
                                target=self._input_callback,
                            )
                    else:
                        self._draw_standard(data, draw)
                        self._event_bus.add_event_listener(
                            event_type="host",
                            entity_id=f"{self._current_screen}_hoststats",
                            listener_id=f"oled_{self._current_screen}",
                            target=self._standard_callback,
                        )
        else:
            self._next_screen()
            return

        if self._notice is not None:
            self.start_sleep_timer(NOTICE_RETURN_S)
        elif self._sleep_timeout.total_seconds > 0:
            self.start_sleep_timer()

    def _update_display(self) -> None:
        """Update OLED display without re-registering listeners."""
        if self._sleep or self._current_screen == NOTICE:
            return

        try:
            data = self._host_data.get(self._current_screen)
            if not data:
                return

            if self._current_screen == "web":
                self._draw_qr_code(url=str(data))
            elif isinstance(data, dict):
                with canvas(self._device) as draw:
                    if self._grouped_outputs_by_expander and self._current_screen in self._grouped_outputs_by_expander:
                        self._draw_output(data, draw)
                    elif self._current_screen == UPTIME:
                        self._draw_uptime(draw)
                    elif self._input_groups and self._current_screen in self._input_groups:
                        self._draw_input(data, draw)
                    else:
                        self._draw_standard(data, draw)
        except Exception as e:
            _LOGGER.error(f"Failed to update OLED display: {e}")

    def _draw_standard(self, data: dict, draw: ImageDrawType) -> None:
        """Draw standard information about host screen."""
        draw.text(
            (1, 1),
            self._current_screen.replace("_", " ").capitalize(),
            font=fonts["big"],
            fill=WHITE,
        )
        row_no = START_ROW
        for k in data:
            draw.text(
                (3, row_no),
                f"{k} {data[k]}",
                font=fonts["small"],
                fill=WHITE,
            )
            row_no += 15

    def _draw_uptime(self, draw: ImageDrawType) -> None:
        """Draw uptime screen with boneIO logo."""
        uptime_data = self._host_data.get(UPTIME)

        if not isinstance(uptime_data, dict):
            # Fallback for simple string data
            draw.text((1, 1), "Uptime", font=fonts["big"], fill=WHITE)
            draw.text((3, START_ROW), str(uptime_data), font=fonts["small"], fill=WHITE)
            return

        # Draw boneIO logo at the top (split into two parts)
        draw.text((3, 3), "bone", font=fonts["danube"], fill=WHITE)
        draw.text((53, 3), "iO", font=fonts["danube"], fill=WHITE)

        # Check if data follows the format with position info
        if all(isinstance(v, dict) and "data" in v for v in uptime_data.values()):
            for k in uptime_data:
                text = uptime_data[k]["data"]
                font_size_key = uptime_data[k]["fontSize"]
                font_to_use = fonts.get(font_size_key, fonts["small"])
                col = uptime_data[k]["col"]
                row = uptime_data[k]["row"]

                # Use UPTIME_ROWS for Y positioning
                y_position = UPTIME_ROWS[row] if row < len(UPTIME_ROWS) else 22 + row * 10

                # Display as "key: value" format
                draw.text(
                    (col, y_position),
                    f"{k}: {text}",
                    font=font_to_use,
                    fill=WHITE,
                )
        else:
            # Old format - simple key-value pairs
            row_no = START_ROW
            for key, value in uptime_data.items():
                draw.text(
                    (3, row_no),
                    f"{key}: {value}",
                    font=fonts["small"],
                    fill=WHITE,
                )
                row_no += 15

    def start_sleep_timer(self, seconds: float | None = None) -> None:
        """Start sleep timer.

        Args:
            seconds: Idle time instead of the configured screensaver timeout.
        """
        if self._cancel_sleep_handle:
            self._cancel_sleep_handle()

        delay = (
            timedelta(seconds=seconds) if seconds is not None else self._sleep_timeout.as_timedelta
        )
        self._cancel_sleep_handle = async_track_point_in_time(
            loop=asyncio.get_running_loop(),
            job=self._sleep_callback,
            point_in_time=utcnow() + delay,
        )

    async def _sleep_callback(self, timestamp) -> None:
        """Sleep callback."""
        if self._notice is not None:
            # Not while a notice stands: back to it instead.
            self._cancel_sleep_handle = None
            self._show(NOTICE)
            return
        self._sleep = True
        self._cancel_sleep_handle = None
        with canvas(self._device) as draw:
            draw.rectangle(self._device.bounding_box, outline="black", fill="black")
        _LOGGER.debug("OLED display sleeping")

    def wake_up(self) -> None:
        """Wake up display and restart sleep timer."""
        self._sleep = False
        if self._cancel_sleep_handle:
            self._cancel_sleep_handle()
            self._cancel_sleep_handle = None
        # Use render_display() (not _update_display) so the sleep timer
        # is restarted.  Previously _update_display() was used, which
        # never schedules start_sleep_timer() — causing the screen to
        # stay on forever after a single-click wake-up.
        self.render_display()

    def shutdown(self) -> None:
        """Shutdown OLED display."""
        if self._cancel_sleep_handle:
            self._cancel_sleep_handle()
        if self._notice_check_handle is not None:
            self._notice_check_handle.cancel()
            self._notice_check_handle = None
        # Clear display
        try:
            with canvas(self._device) as draw:
                draw.rectangle([0, 0, 127, 63], outline=0, fill=0)
        except Exception as e:
            _LOGGER.error(f"Failed to shutdown OLED display: {e}")
