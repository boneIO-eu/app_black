"""Display manager - handles OLED display.

This module manages OLED display functionality.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from boneio.const import SHOW_HA
from boneio.core.config.yaml_util import normalize_section
from boneio.exceptions import EntriesFailed, GPIOInputException, I2CError, NotApplied

if TYPE_CHECKING:
    from boneio.core.manager import Manager

_LOGGER = logging.getLogger(__name__)

#: What may stand on the display in place of the screens, the one that goes
#: first first. ``setup`` is the factory station's too, which needs none.
NOTICES = ("migration", "alarms", "setup", "panel", "hang")


class DisplayManager:
    """Manages OLED display.
    
    This manager handles:
    - OLED display initialization
    - Screen management and configuration
    - Display updates
    - OLED button input
    
    Args:
        manager: Parent Manager instance
        oled_config: OLED configuration dictionary
    """

    #: Which of the notices the display has.
    _shown_notice: str | None = None

    def __init__(
        self,
        manager: Manager,
        oled_config: dict[str, Any],
        early_oled_device: Any | None = None,
    ):
        """Initialize display manager.
        
        Args:
            manager: Parent Manager instance
            oled_config: OLED configuration dictionary
            early_oled_device: Pre-initialized sh1106 device from early startup
        """
        self._manager = manager
        self._oled = None
        self._host_data = None
        self._screens = []
        self._configured_screen_order = []
        self._input_groups = []
        self._early_oled_device = early_oled_device
        #: The notices that stand, shown or not: title, lines, still needed.
        self._notices: dict[str, tuple[str, Callable[[], list[str]], Callable[[], bool]]] = {}
        
        # Configure OLED if enabled
        if oled_config:
            self._configure_oled(oled_config)
        
        _LOGGER.info(
            "DisplayManager initialized with %d screens",
            len(self._screens)
        )

    def _configure_screen_order(
        self,
        screen_order: list[str],
        grouped_outputs_by_expander: dict[str, Any],
        inputs_length: int,
    ) -> list[str]:
        """Configure screen order by replacing placeholders with actual screens.
        
        Args:
            screen_order: Raw screen order from config (may contain placeholders)
            grouped_outputs_by_expander: Dictionary of output groups
            inputs_length: Number of input groups
            
        Returns:
            Configured screen order with placeholders replaced
        """
        configured_screens = screen_order.copy()
        
        # Replace "outputs" placeholder with actual output group names
        try:
            outputs_index = configured_screens.index("outputs")
            output_groups = list(grouped_outputs_by_expander.keys())
            if output_groups:
                # Remove placeholder and insert actual output groups
                configured_screens.pop(outputs_index)
                configured_screens[outputs_index:outputs_index] = output_groups
                _LOGGER.debug("Configured output screens: %s", output_groups)
            else:
                # No outputs, remove placeholder
                configured_screens.pop(outputs_index)
                _LOGGER.debug("No outputs configured, removing placeholder")
        except ValueError:
            # "outputs" not in list, skip
            pass
        
        # Replace "inputs" placeholder with actual input group names
        try:
            inputs_index = configured_screens.index("inputs")
            input_groups = [
                f"Inputs screen {i + 1}"
                for i in range(inputs_length)
            ]
            if input_groups:
                # Remove placeholder and insert actual input groups
                configured_screens.pop(inputs_index)
                configured_screens[inputs_index:inputs_index] = input_groups
                self._input_groups = input_groups
                _LOGGER.debug("Configured input screens: %s", input_groups)
            else:
                # No inputs, remove placeholder
                configured_screens.pop(inputs_index)
                _LOGGER.debug("No inputs configured, removing placeholder")
        except ValueError:
            # "inputs" not in list, skip
            self._input_groups = []
        
        _LOGGER.info("Final screen order: %s", configured_screens)
        return configured_screens

    def _configure_oled(self, oled_config: dict[str, Any]) -> None:
        """Configure OLED display.
        
        Args:
            oled_config: OLED configuration dictionary
        """
        try:
            _LOGGER.debug("Initializing OLED display")
            
            # Lazy import - OLED is optional
            from boneio.const import OLED_PIN
            from boneio.core.system import HostData
            from boneio.hardware.display import Oled
            
            self._screens = oled_config.get("screens", [])
            extra_sensors = oled_config.get("extra_screen_sensors", [])
            # Use screen_order if provided, otherwise use screens as default order
            raw_screen_order = oled_config.get("screen_order", self._screens)
            
            _LOGGER.debug("OLED config - screens: %s, raw_screen_order: %s", self._screens, raw_screen_order)
            
            host_data = HostData(
                manager=self._manager,
                event_bus=self._manager._event_bus,
                enabled_screens=self._screens,
                output=self._manager.outputs.grouped_outputs_by_expander,
                inputs=self._manager.inputs.get_all_inputs(),
                temp_sensor=(
                    self._manager.sensors.get_all_temp_sensors()[0]
                    if self._manager.sensors.get_all_temp_sensors()
                    else None
                ),
                ina219=(
                    (self._manager.sensors.get_ina219_sensors() or self._manager.sensors.get_ina226_sensors())[0]
                    if (self._manager.sensors.get_ina219_sensors() or self._manager.sensors.get_ina226_sensors())
                    else None
                ),
                extra_sensors=extra_sensors,
            )
            self._host_data = host_data
            # Configure screen order (replace placeholders)
            self._configured_screen_order = self._configure_screen_order(
                screen_order=raw_screen_order,
                grouped_outputs_by_expander=self._manager.outputs.grouped_outputs_by_expander,
                inputs_length=host_data.inputs_length,
            )
            
            # Initialize OLED display
            from boneio.core.utils import TimePeriod
            
            self._oled = Oled(
                host_data=host_data,
                grouped_outputs_by_expander=list(self._manager.outputs.grouped_outputs_by_expander.keys()),
                sleep_timeout=oled_config.get("screensaver_timeout", TimePeriod(seconds=30)),
                screen_order=self._configured_screen_order,
                input_groups=self._input_groups,
                event_bus=self._manager._event_bus,
                i2c_bus=self._manager._i2cbusio,
                device=self._early_oled_device,
            )
            self._oled.on_notice_cleared = self._settle_notices
            
            # Configure OLED button as event input
            if OLED_PIN not in self._manager.inputs.get_all_inputs():
                from boneio.const import ID
                
                oled_button = self._manager.inputs._configure_event_sensor(
                    gpio={ID: "oled_button", SHOW_HA: False},
                    pin=OLED_PIN,
                    actions={},
                )
                
                if oled_button:
                    self._manager.inputs._inputs["oled_button"] = oled_button
                    _LOGGER.info("OLED button configured on pin %s", OLED_PIN)
            
            self._oled.render_display()
            
            # Signal early_oled to stop rendering — DisplayManager owns the screen now
            from boneio.hardware.display.early_oled import handoff
            handoff()
            
            _LOGGER.info("OLED display configured successfully")
            
        except (GPIOInputException, I2CError) as err:
            _LOGGER.error("Can't configure OLED display: %s", err)
            # Store error in manager for WebUI display
            self._manager._hardware_errors.append({
                'type': 'display',
                'id': 'oled',
                'name': 'OLED Display',
                'address': 0x3C,
                'error': str(err),
                'message': f"OLED display at address 0x3C: {err}",
            })
        except ImportError as err:
            _LOGGER.error("Failed to import OLED modules: %s", err)
        except Exception as err:
            _LOGGER.error("Unexpected error configuring OLED: %s", err)
            # Store error in manager for WebUI display
            self._manager._hardware_errors.append({
                'type': 'display',
                'id': 'oled',
                'name': 'OLED Display',
                'address': 0x3C,
                'error': str(err),
                'message': f"OLED display: {err}",
            })

    def get_oled(self) -> Any | None:
        """Get OLED display instance.
        
        Returns:
            Oled instance or None
        """
        return self._oled

    def get_screens(self) -> list[str]:
        """Get list of enabled screens.
        
        Returns:
            List of screen names
        """
        return self._screens
    
    def get_configured_screen_order(self) -> list[str]:
        """Get configured screen order (with placeholders replaced).
        
        Returns:
            List of configured screen names
        """
        return self._configured_screen_order
    
    def get_input_groups(self) -> list[str]:
        """Get list of input group screens.
        
        Returns:
            List of input group names
        """
        return self._input_groups

    def notify_mqtt_state_changed(self) -> None:
        """Notify that MQTT connection state has changed.

        Triggers an immediate UPTIME sensor refresh so the OLED shows
        the updated MQTT status without waiting for the next polling tick.
        """
        if self._host_data is not None:
            self._host_data.refresh_mqtt_status()

    def show_notice(
        self, kind: str, title: str, lines: Callable[[], list[str]], still_needed: Callable[[], bool]
    ) -> bool:
        """Keep a notice on the display for as long as it is needed.

        There is one at a time, the first of :data:`NOTICES` that stands. The
        others wait, and whichever ends gives its place to the next one.

        Args:
            kind: One of :data:`NOTICES`; it takes the place of an earlier one
                of its kind.
            title: See :meth:`boneio.hardware.display.Oled.show_notice`, as the
                two below.
            lines: Returns the lines under the title.
            still_needed: Returns False once it can go.

        Returns:
            False when the screens do not run, so there is nothing to show it on.
        """
        if self._oled is None:
            return False
        self._notices[kind] = (title, lines, still_needed)
        self._settle_notices(kind)
        return True

    def _settle_notices(self, new: str | None = None) -> None:
        """Give the display to the first notice that stands. ``new`` is drawn again if it has it."""
        if self._oled is None:
            return
        shown = self._shown_notice if self._oled.notice is not None else None
        for kind in NOTICES:
            if kind not in self._notices:
                continue
            title, lines, still_needed = self._notices[kind]
            try:
                needed = still_needed()
            except Exception as err:  # noqa: BLE001 - as the display itself: rather too long than not at all
                _LOGGER.debug("Could not check the %s notice: %s", kind, err)
                needed = True
            if not needed:
                del self._notices[kind]
                continue
            if kind != shown or kind == new:
                self._shown_notice = kind
                self._oled.show_notice(title, lines, still_needed)
            return

    def show_migration_progress(self, pct: int, message: str) -> None:
        """Say on the display that system migrations are running.

        They run before the web server starts and can take minutes — an apt
        install on a controller several releases behind. Until now the display
        froze on the host/version screen, the panel did not answer, and the
        controller looked hung to whoever had just updated it: exactly when
        somebody pulls the plug.

        Args:
            pct: Share of the pending migrations already done.
            message: The runner's line for the migration now running.
        """
        step = message.removeprefix("Applying migration ")
        try:
            if self._oled is not None:
                self.show_notice(
                    "migration", "Updating", lambda: ["Do not power off.", f"{pct}% {step}"], lambda: True
                )
            else:
                # No oled: section, so early_oled still owns the screen.
                from boneio.hardware.display.early_oled import draw_status

                draw_status(f"Updating system {pct}%", device=self._early_oled_device)
        except Exception as err:  # noqa: BLE001 - never stop a migration over the display
            _LOGGER.debug("Could not show migration progress on the OLED: %s", err)

    def clear_migration_progress(self) -> None:
        """Take the migration notice down once the migrations are over."""
        if self._oled is None:
            return
        try:
            if self._notices.pop("migration", None) and self._shown_notice == "migration":
                self._oled.clear_notice()
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Could not clear migration progress on the OLED: %s", err)

    def show_alarms(self) -> None:
        """Keep the alarms about the controller itself on the display while they stand.

        Their notice takes in new values, a second alarm and the end of one by
        itself, so one that stands is left alone.
        """
        try:
            if self._manager.raised_alarms and "alarms" not in self._notices:
                self.show_notice(
                    "alarms",
                    "Warning",
                    lambda: [line for alarm in self._manager.raised_alarms for line in alarm.display_lines()],
                    lambda: bool(self._manager.raised_alarms),
                )
        except Exception as err:  # noqa: BLE001 - the display must not stop the readings
            _LOGGER.debug("Could not show the alarms on the OLED: %s", err)

    def reload_oled(self) -> None:
        """Hot-reload OLED configuration from file.
        
        Reloads screens list, screen order, extra sensors, and screensaver timeout
        without reinitializing the I2C hardware.

        Raises:
            RuntimeError: The display is configured and not running.
        """
        if not self._oled:
            _LOGGER.warning("Cannot reload OLED: display not initialized")
            oled_config = self._manager._config_helper.get_config().get("oled")
            if oled_config and oled_config.get("enabled") is not False:
                raise NotApplied("the display is not running; it is started with the controller", restart=True)
            # Turned off: that it did not start is no error any more.
            errors = self._manager._hardware_errors
            errors[:] = [error for error in errors if error["type"] != "display"]
            return

        try:
            config = self._manager._config_helper.get_config()
            oled_config = config.get("oled", {})

            if not oled_config or oled_config.get("enabled") is False:
                _LOGGER.info("OLED disabled in config, shutting down display")
                self._oled.shutdown()
                self._oled = None
                return

            # as start-up would have read it, but for ``enabled``: without it the display is on
            errors: list[str] = []
            oled_config = normalize_section("oled", oled_config, errors)
            if errors:
                raise EntriesFailed(errors)

            # Update screens
            new_screens = oled_config.get("screens", self._screens)
            self._screens = new_screens

            # Update screen order
            raw_screen_order = oled_config.get("screen_order", new_screens)
            self._configured_screen_order = self._configure_screen_order(
                screen_order=raw_screen_order,
                grouped_outputs_by_expander=self._manager.outputs.grouped_outputs_by_expander,
                inputs_length=len(self._input_groups) if self._input_groups else 0,
            )

            # Update OLED screen cycle
            from itertools import cycle
            self._oled._screen_order = self._configured_screen_order
            self._oled._screen_cycle = cycle(self._configured_screen_order) if self._configured_screen_order else cycle(["uptime"])
            next(self._oled._screen_cycle)  # Skip first so next() shows second screen

            # Update screensaver timeout
            from boneio.core.utils.timeperiod import parse_time_to_seconds
            timeout_seconds = parse_time_to_seconds(
                oled_config.get("screensaver_timeout"), default=60.0
            )
            from boneio.core.utils import TimePeriod
            self._oled._sleep_timeout = TimePeriod(seconds=int(timeout_seconds))

            # Reset to first screen and refresh
            # The notice, if one stands, stays first.
            self._oled._current_screen = self._oled.first_screen()
            self._oled.render_display()

            _LOGGER.info(
                "OLED reloaded: %d screens, timeout=%ds",
                len(self._configured_screen_order),
                int(timeout_seconds),
            )
        except Exception as e:
            _LOGGER.error("Failed to reload OLED configuration: %s", e, exc_info=True)
            raise

    async def send_ha_autodiscovery(self) -> None:
        """Send Home Assistant autodiscovery for OLED entities."""
        # OLED typically doesn't have HA entities
        # But OLED button is handled by InputManager
        pass
