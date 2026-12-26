"""GPIO Manager using libgpiod for BeagleBone GPIO control."""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

import gpiod
from gpiod import LineSettings
from gpiod.line import Bias, Direction, Edge

from boneio.const import PINS
from boneio.hardware.udev_wait import RETRY_SECONDS, NodeWait, is_not_ready

if TYPE_CHECKING:
    from boneio.components.input.detectors import BinarySensorDetector, MultiClickDetector

_LOGGER = logging.getLogger(__name__)


@dataclass
class GpioInputDefinition:
    """Definition of a GPIO input."""

    name: str
    pin: str
    chip: int
    line: int
    bias: Bias
    detector: MultiClickDetector | BinarySensorDetector  # Type hints for detectors


class GpioManager:
    """Centralized GPIO manager using libgpiod."""

    # BeagleBone Black hardware limit for debounce via gpiod
    MAX_DEBOUNCE_MS = 7

    def __init__(self, loop: asyncio.AbstractEventLoop, debounce_ms: int = 7):
        """Initialize GPIO manager.

        Args:
            loop: Asyncio event loop
            debounce_ms: Debounce time in milliseconds (max 7ms for BeagleBone hardware)

        Raises:
            ValueError: If debounce_ms exceeds hardware limit
        """
        if debounce_ms > self.MAX_DEBOUNCE_MS:
            raise ValueError(f"debounce_ms={debounce_ms} exceeds BeagleBone hardware limit of {self.MAX_DEBOUNCE_MS}ms")
        self._loop = loop
        # Awaited between attempts to open a chip; a test swaps in a fake clock.
        self._sleep = asyncio.sleep
        self._debounce_ms = debounce_ms
        self._inputs: list[GpioInputDefinition] = []
        self._requests: dict[int, gpiod.LineRequest] = {}
        self._file_descriptors: list[int] = []
        self._aliases: dict[tuple[int, int], str] = {}
        self._detectors: dict[tuple[int, int], MultiClickDetector | BinarySensorDetector] = {}
        self._running = False
        self._on_start_callbacks: list[Callable[[], None]] = []

    async def _cleanup_stale_requests(self) -> None:
        """Try to cleanup any stale GPIO line requests."""
        # This is a safety measure - if previous process crashed
        # Note: gpiod doesn't provide a direct way to force-release lines
        # The best we can do is wait a bit and let the kernel clean up
        await asyncio.sleep(0.1)

    def add_input(self, name: str, pin: str, detector: MultiClickDetector | BinarySensorDetector) -> None:
        """Add a GPIO input to monitor.

        Args:
            name: Name of the input
            pin: Pin name (e.g., "P8_30")
            detector: Detector instance (MultiClickDetector or BinarySensorDetector)
        """
        if pin not in PINS:
            _LOGGER.error("Pin %s not found in PINS mapping", pin)
            return

        pin_info = PINS[pin]
        chip = pin_info["chip"]
        line = pin_info["line"]
        key = (chip, line)

        # Check if pin is already registered
        if key in self._detectors:
            if self._running:
                # During runtime, just update the detector (for reload scenarios)
                _LOGGER.info("Pin %s already registered, updating detector", pin)
                self._detectors[key] = detector
                self._aliases[key] = f"{name} ({pin})"
                return
            else:
                _LOGGER.warning("Pin %s already registered during init, skipping", pin)
                return

        # Cannot add new GPIO lines while manager is running (gpiod limitation)
        if self._running:
            _LOGGER.error(
                "Cannot add new GPIO pin %s while manager is running. This pin was not configured at startup.", pin
            )
            return

        # Pull-up/pull-down comes from the kernel overlay, not from us.
        bias = Bias.AS_IS

        input_def = GpioInputDefinition(
            name=name,
            pin=pin,
            chip=chip,
            line=line,
            bias=bias,
            detector=detector,
        )
        self._inputs.append(input_def)

        # Store detector for later use
        self._detectors[key] = detector
        self._aliases[key] = f"{name} ({pin})"

        _LOGGER.debug("Registered input %s on pin %s (chip%d, line%d)", name, pin, chip, line)

    async def _start_debug_mode(
        self,
        chip: int,
        chip_definitions: list[GpioInputDefinition],
        config: dict[tuple[int, ...], LineSettings],
        consumer: str,
    ) -> tuple[dict[tuple[int, ...], LineSettings], list[tuple[int, str]]]:
        """Debug mode: Test each line individually to identify problematic ones.

        Returns:
            Tuple of (successful_lines, failed_lines)
        """
        successful_lines = {}
        failed_lines = []

        _LOGGER.info("🔍 DEBUG MODE: Testing lines individually on chip %d", chip)

        for line_tuple, settings in config.items():
            line_num = line_tuple[0]
            # Find the input name for this line
            input_name = "unknown"
            for inp in chip_definitions:
                if inp.line == line_num:
                    input_name = f"{inp.name} ({inp.pin})"
                    break

            _LOGGER.info("  Testing line %d (%s)...", line_num, input_name)

            # Try to request this single line
            single_config = {line_tuple: settings}
            try:
                test_request = gpiod.request_lines(
                    f"/dev/gpiochip{chip}",
                    consumer=f"{consumer}-test-line{line_num}",
                    config=single_config,  # type: ignore[arg-type]
                )
                # Success! Release immediately and add to successful list
                test_request.release()
                successful_lines[line_tuple] = settings
                _LOGGER.info("    ✓ Line %d (%s) is available", line_num, input_name)
            except OSError as err:
                if err.errno == 16:
                    _LOGGER.error("    ✗ Line %d (%s) is BUSY!", line_num, input_name)
                    failed_lines.append((line_num, input_name))
                else:
                    _LOGGER.error("    ✗ Line %d (%s) error: %s", line_num, input_name, err)
                    failed_lines.append((line_num, input_name))
            except ValueError as err:
                _LOGGER.error("    ✗ Line %d (%s) invalid config: %s", line_num, input_name, err)
                failed_lines.append((line_num, input_name))

        return successful_lines, failed_lines

    async def _request_lines_when_ready(
        self, chip: int, consumer: str, config: dict[tuple[int, ...], LineSettings]
    ) -> gpiod.LineRequest:
        """Request the chip's lines, waiting for udev if it has to.

        On the first boot of a fresh image boneIO can get here before udev
        has handed /dev/gpiochip* to the gpio group. One attempt used to be
        all there was: the chip was logged as failed and skipped, and its
        inputs stayed dead until someone restarted boneIO by hand. Now a
        missing or not yet accessible chip is retried once a second within
        the startup budget shared with the I2C bus
        (:mod:`boneio.hardware.udev_wait`). The sleep is awaited, so the event
        loop keeps running. When the budget runs out, or on any other error,
        the original error is raised and start() reports and skips the chip
        as before.
        """
        path = f"/dev/gpiochip{chip}"
        node = NodeWait(path, _LOGGER)
        while True:
            try:
                request = gpiod.request_lines(
                    path,
                    consumer=consumer,
                    config=config,  # type: ignore[arg-type]
                )
            except OSError as err:
                if node.retry(err):
                    await self._sleep(RETRY_SECONDS)
                    continue
                if node.waiting and is_not_ready(err):
                    _LOGGER.error("%s still not accessible after %.0f s", path, node.elapsed)
                raise
            node.opened()
            return request

    async def start(self, debug_mode: bool = False) -> None:
        """Start monitoring GPIO inputs.

        Args:
            debug_mode: If True, test each line individually to identify issues (slower).
                       If False, request all lines at once (faster, production mode).
        """
        if self._running:
            _LOGGER.warning("GPIO manager already running")
            return

        if not self._inputs:
            _LOGGER.warning("No GPIO inputs registered")
            return

        _LOGGER.info("Starting GPIO manager with %d inputs", len(self._inputs))
        for inp in self._inputs:
            _LOGGER.debug("  Input: %s (chip%d/line%d)", inp.name, inp.chip, inp.line)

        # Try to clean up any stale line requests first
        await self._cleanup_stale_requests()

        # Group inputs by chip
        grouped_inputs: dict[int, list[GpioInputDefinition]] = defaultdict(list)
        for input_def in self._inputs:
            grouped_inputs[input_def.chip].append(input_def)

        # Create line requests for each chip
        for chip, chip_definitions in grouped_inputs.items():
            config: dict[tuple[int, ...], LineSettings] = {}
            alias_map: dict[tuple[int, int], str] = {}

            for definition in chip_definitions:
                settings_kwargs = {
                    "direction": Direction.INPUT,
                    "edge_detection": Edge.BOTH,
                    "bias": definition.bias,
                }
                # Note: BeagleBone hardware debounce can cause issues with Edge.BOTH
                # Use software debounce in detectors instead
                # if self._debounce_ms > 0 and self._debounce_ms <= self.MAX_DEBOUNCE_MS:
                #     settings_kwargs["debounce_period"] = timedelta(
                #         milliseconds=self._debounce_ms
                #     )

                config[(definition.line,)] = LineSettings(**settings_kwargs)
                alias = f"{definition.name} ({definition.pin})"
                key = (chip, definition.line)
                alias_map[key] = alias

            consumer = f"boneio-chip{chip}"
            _LOGGER.info("Configuring chip %d with %d lines", chip, len(config))

            if debug_mode:
                # Debug mode: Test each line individually
                successful_lines, failed_lines = await self._start_debug_mode(chip, chip_definitions, config, consumer)

                # If any lines failed, report and skip this chip
                if failed_lines:
                    _LOGGER.error(
                        "Chip %d: %d/%d lines failed. Failed lines: %s",
                        chip,
                        len(failed_lines),
                        len(config),
                        [f"{line}({name})" for line, name in failed_lines],
                    )
                    _LOGGER.error("Skipping chip %d due to busy/invalid lines", chip)
                    continue

                config = successful_lines
                _LOGGER.info("All lines on chip %d tested OK, requesting together...", chip)

            # Request all lines at once (fast mode or after debug validation)
            try:
                request = await self._request_lines_when_ready(chip, consumer, config)
                self._requests[chip] = request
                _LOGGER.info("✓ Successfully configured chip %d with %d lines", chip, len(config))
            except OSError as err:
                if err.errno == 16:
                    _LOGGER.error(
                        "GPIO chip %d lines are BUSY (attempted: %s). "
                        "Another boneio process may still be running. Check: sudo cat /sys/kernel/debug/gpio",
                        chip,
                        list(config.keys()),
                    )
                    if not debug_mode:
                        _LOGGER.info("💡 Tip: Restart with debug_mode=True to identify which specific line is busy")
                _LOGGER.error("Failed to request lines on chip %d: %s", chip, err)
                continue

            summary = ", ".join(f"{alias} (line {line})" for (_, line), alias in alias_map.items())
            _LOGGER.info("Monitoring /dev/gpiochip%s on: %s", chip, summary)

        # Register readers in asyncio loop
        for chip, request in self._requests.items():
            fd = request.fileno()
            self._file_descriptors.append(fd)
            self._loop.add_reader(fd, self._handle_gpiod_events, chip, request)

        self._running = True
        _LOGGER.info("GPIO manager started monitoring %d inputs", len(self._inputs))

        # Execute on-start callbacks
        if self._on_start_callbacks:
            _LOGGER.debug("Executing %d on-start callbacks", len(self._on_start_callbacks))
            for callback in self._on_start_callbacks:
                try:
                    callback()
                except Exception as e:
                    _LOGGER.error("Error in on-start callback: %s", e)
            self._on_start_callbacks.clear()

        # Seed detectors with current GPIO state to prevent phantom events
        # at boot.  Must run after on-start callbacks so detectors are ready.
        self._seed_initial_states()

    def _seed_initial_states(self) -> None:
        """Read current GPIO states and seed detectors to prevent phantom presses.

        At boot, some GPIO pins may already be LOW (e.g. button circuits pulling
        down through pull-up resistors).  gpiod generates a FALLING_EDGE for
        this initial state, which the detector interprets as a real button
        press — scheduling a long press timer that fires 400ms later and
        triggers an action.

        By setting ``_boot_press_suppressed`` on the detector, the first
        FALLING_EDGE records the kernel timestamp (for debounce) but does
        NOT schedule the long press timer.  The subsequent RISING_EDGE
        (when the user actually presses) is caught by the stale-release
        guard and handled correctly.
        """
        from boneio.components.input.detectors import MultiClickDetector

        seeded = 0
        for chip, request in self._requests.items():
            for (c, line), detector in self._detectors.items():
                if c != chip:
                    continue
                if not isinstance(detector, MultiClickDetector):
                    continue
                try:
                    values = request.get_values([line])
                    pin_is_low = not bool(values[0])
                except Exception as exc:
                    _LOGGER.debug(
                        "Could not read initial state for chip%d/line%d: %s",
                        chip, line, exc,
                    )
                    continue

                if pin_is_low:
                    alias = self._aliases.get((chip, line), f"chip{chip}/line{line}")
                    _LOGGER.info(
                        "GPIO %s is LOW at startup — arming boot press suppression",
                        alias,
                    )
                    detector._boot_press_suppressed = True
                    seeded += 1

        if seeded:
            _LOGGER.info(
                "Armed boot press suppression on %d GPIO detector(s)", seeded
            )

        # Install GPIO readback callbacks on detectors for missed-RELEASE detection.
        # During long press, detectors periodically call this to verify the physical
        # pin state hasn't changed without an edge event.
        self._install_gpio_readback()

    def _install_gpio_readback(self) -> None:
        """Install GPIO readback callbacks on MultiClickDetectors.

        Creates a closure for each detector that reads the physical GPIO line state
        via gpiod get_values(). The detector calls this every ~3s during long press
        to catch missed RISING_EDGE events (EMI, kernel bugs, etc.).
        """
        from boneio.components.input.detectors import MultiClickDetector

        installed = 0
        for chip, request in self._requests.items():
            for (c, line), detector in self._detectors.items():
                if c != chip:
                    continue
                if not isinstance(detector, MultiClickDetector):
                    continue

                # Create a closure capturing this specific chip/line/request
                def make_readback(req: gpiod.LineRequest, ln: int) -> Callable[[], bool | None]:
                    """Create readback function for a specific GPIO line.

                    Args:
                        req: gpiod LineRequest for this chip.
                        ln: Line offset within the chip.

                    Returns:
                        Function returning True if pin is HIGH (released), False if LOW.
                    """
                    def readback() -> bool | None:
                        values = req.get_values([ln])
                        return bool(values[0])
                    return readback

                detector._gpio_readback_fn = make_readback(request, line)
                installed += 1

        if installed:
            _LOGGER.info(
                "Installed GPIO readback on %d MultiClickDetector(s) for missed-RELEASE detection",
                installed,
            )

    def _handle_gpiod_events(self, chip: int, request: gpiod.LineRequest) -> None:
        """Handle GPIO events from libgpiod.

        Args:
            chip: GPIO chip number
            request: Line request object
        """
        for event in request.read_edge_events():
            line = event.line_offset
            key = (chip, line)

            if key in self._detectors:
                detector = self._detectors[key]
                alias = self._aliases.get(key, f"chip{chip}/line{line}")

                _LOGGER.debug(
                    "GPIO event: %s edge on %s",
                    "rising" if event.event_type == event.Type.RISING_EDGE else "falling",
                    alias,
                )

                # Call the detector's handle_event method
                try:
                    detector.handle_event(event)
                except Exception as exc:
                    _LOGGER.error(
                        "Error in GPIO detector for %s: %s",
                        alias,
                        exc,
                        exc_info=True,
                    )

    def read_value(self, pin: str) -> bool:
        """Read current value of a GPIO pin.

        Args:
            pin: Pin name (e.g., "P8_30")

        Returns:
            True if pin is high, False if low
        """
        if pin not in PINS:
            _LOGGER.error("Pin %s not found in PINS mapping", pin)
            return False

        pin_info = PINS[pin]
        chip = pin_info["chip"]
        line = pin_info["line"]

        if chip not in self._requests:
            _LOGGER.error("Chip %d not initialized", chip)
            return False

        request = self._requests[chip]
        values = request.get_values([line])
        # get_values returns a list with one element (index 0) for the requested line
        return bool(values[0])

    def is_pin_registered(self, pin: str) -> bool:
        """Check if a pin is registered with the GPIO manager.

        Args:
            pin: Pin name to check

        Returns:
            True if pin is registered, False otherwise
        """
        if pin not in PINS:
            return False

        pin_info = PINS[pin]
        key = (pin_info["chip"], pin_info["line"])
        return key in self._detectors

    def is_unread(self, pin: str) -> bool:
        """Whether ``pin`` was registered and its changes are not read: the lines of its chip were refused."""
        return self.is_pin_registered(pin) and not (self._running and PINS[pin]["chip"] in self._requests)

    @property
    def is_running(self) -> bool:
        """Check if GPIO manager is running.

        Returns:
            True if manager is running and ready to read values
        """
        return self._running

    @property
    def monitoring_all_inputs(self) -> bool:
        """A failed chip can be skipped while the other readers keep running."""
        return self._running and bool(self._inputs) and all(
            item.chip in self._requests for item in self._inputs
        )

    def register_on_start_callback(self, callback: Callable[[], None]) -> None:
        """Register a callback to be executed when GPIO manager starts.

        If the manager is already running, the callback is executed immediately.
        Otherwise, it will be executed after start() completes.

        Args:
            callback: Function to call when GPIO manager is ready
        """
        if self._running:
            # Already running, execute immediately
            try:
                callback()
            except Exception as e:
                _LOGGER.error("Error in on-start callback: %s", e)
        elif callback not in self._on_start_callbacks:
            # Queue for later execution — once: MQTT connects queue the same
            # state resend again and again while GPIO has not started.
            self._on_start_callbacks.append(callback)

    async def stop(self) -> None:
        """Stop monitoring GPIO inputs and cleanup resources."""
        if not self._running:
            return

        _LOGGER.info("Stopping GPIO manager...")

        # Remove readers from event loop
        for fd in self._file_descriptors:
            self._loop.remove_reader(fd)

        # Release line requests
        for request in self._requests.values():
            request.release()

        self._file_descriptors.clear()
        self._requests.clear()
        self._running = False

        _LOGGER.info("GPIO manager stopped")


# Global GPIO manager instance
_gpio_manager: GpioManager | None = None


def get_gpio_manager(loop: asyncio.AbstractEventLoop | None = None, debounce_ms: int = 7) -> GpioManager:
    """Get or create the global GPIO manager instance.

    Args:
        loop: Asyncio event loop (required on first call)
        debounce_ms: Debounce time in milliseconds

    Returns:
        Global GPIO manager instance
    """
    global _gpio_manager

    if _gpio_manager is None:
        if loop is None:
            raise ValueError("Event loop required to create GPIO manager")
        _gpio_manager = GpioManager(loop, debounce_ms)

    return _gpio_manager
