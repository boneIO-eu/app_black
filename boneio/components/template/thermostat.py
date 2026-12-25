"""BoneIO Thermostat — bang-bang climate controller.

Reads temperature from any boneIO sensor (I2C, Dallas, Modbus, ADC) and
controls an output (relay) to maintain the target temperature using
hysteresis-based on/off control.

Exposed to Home Assistant as ``climate`` entity via MQTT autodiscovery.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from boneio.const import CLIMATE, OFF, ON, SENSOR, STATE

if TYPE_CHECKING:
    from boneio.components.output.basic import BasicOutput
    from boneio.core.events.bus import EventBus
    from boneio.core.messaging.basic import MessageBus

_LOGGER = logging.getLogger(__name__)

# HA climate modes
MODE_OFF = "off"
MODE_HEAT = "heat"

# HA climate actions
ACTION_OFF = "off"
ACTION_IDLE = "idle"
ACTION_HEATING = "heating"

# How long a heater found on may wait for the first temperature. Sensors are
# read every minute unless configured otherwise, and some start late.
FIRST_READING_LIMIT_S = 300.0
# How long a command that does not come back holds up what waits for it.
COMMAND_LIMIT_S = 10.0


class BoneIOThermostat:
    """Bang-bang thermostat that controls an output based on temperature.

    Args:
        id: Unique thermostat identifier.
        name: Human-readable name for HA.
        sensor_ids: List of temperature sensor IDs to read (average is used).
        output: The output (relay) to control.
        message_bus: MessageBus for MQTT communication.
        event_bus: EventBus for internal events.
        topic_prefix: MQTT topic prefix.
        mode: Initial climate mode ('heat' or 'off').
        target_temperature: Initial target temperature in °C.
        hysteresis: Temperature hysteresis in °C (default 0.5).
        min_temperature: Minimum settable temperature (default 5).
        max_temperature: Maximum settable temperature (default 35).
        area: Optional area ID for HA sub-device.
    """

    def __init__(
        self,
        id: str,
        name: str,
        sensor_ids: list[str],
        output: BasicOutput,
        message_bus: MessageBus,
        event_bus: EventBus,
        topic_prefix: str,
        mode: str = MODE_HEAT,
        target_temperature: float = 21.0,
        hysteresis: float = 0.5,
        min_temperature: float = 5.0,
        max_temperature: float = 35.0,
        area: str | None = None,
    ) -> None:
        self._id = id
        self._name = name
        self._sensor_ids = sensor_ids
        self._output = output
        self._message_bus = message_bus
        self._event_bus = event_bus
        self._topic_prefix = topic_prefix
        self._area = area

        # Climate state
        self._mode = mode if mode in (MODE_OFF, MODE_HEAT) else MODE_HEAT
        self._target_temperature = target_temperature
        self._hysteresis = hysteresis
        self._min_temperature = min_temperature
        self._max_temperature = max_temperature
        self._current_temperature: float | None = None
        self._action = ACTION_IDLE if self._mode == MODE_HEAT else ACTION_OFF

        # Per-sensor temperature readings for averaging
        self._sensor_readings: dict[str, float] = {}

        # MQTT topics
        self._state_topic = f"{topic_prefix}/{CLIMATE}/{id}"
        self._cmd_mode_topic = f"{topic_prefix}/cmd/{CLIMATE}/{id}/mode/set"
        self._cmd_temp_topic = f"{topic_prefix}/cmd/{CLIMATE}/{id}/temperature/set"

        # Periodic evaluation task
        self._eval_task: asyncio.Task | None = None
        # Last command sent to the output by the control logic
        self._command: asyncio.Future | None = None
        self._stopped = False
        # Running while the output is on and no temperature says yet whether
        # this thermostat calls for it.
        self._first_reading_timer: asyncio.TimerHandle | None = None
        #: The other thermostats with the same output, set by their manager.
        self.sharing: Callable[[], list[BoneIOThermostat]] = lambda: []

        _LOGGER.info(
            "Initialized BoneIOThermostat: id=%s, sensors=%s, output=%s, "
            "target=%.1f°C, hysteresis=%.1f°C",
            id, sensor_ids, output.id, target_temperature, hysteresis,
        )

    # -- Properties ----------------------------------------------------------

    @property
    def id(self) -> str:
        """Get thermostat ID."""
        return self._id

    @property
    def name(self) -> str:
        """Get thermostat name."""
        return self._name

    @property
    def sensor_ids(self) -> list[str]:
        """Get list of temperature sensor IDs."""
        return self._sensor_ids

    @property
    def area(self) -> str | None:
        """Get area ID."""
        return self._area

    @property
    def mode(self) -> str:
        """Get current climate mode."""
        return self._mode

    @property
    def action(self) -> str:
        """Get current climate action."""
        return self._action

    @property
    def target_temperature(self) -> float:
        """Get target temperature."""
        return self._target_temperature

    @property
    def current_temperature(self) -> float | None:
        """Get last known current temperature."""
        return self._current_temperature

    # -- MQTT command handlers -----------------------------------------------

    async def handle_mode_command(self, _topic: str, payload: str) -> None:
        """Handle mode command from HA (off / heat).

        Args:
            _topic: MQTT topic (unused).
            payload: New mode string.
        """
        mode = payload.strip().lower()
        if mode not in (MODE_OFF, MODE_HEAT):
            _LOGGER.warning("Invalid climate mode received: %s", payload)
            return

        if self._stopped:
            return

        _LOGGER.info("Thermostat %s mode changed to %s", self._id, mode)
        self._mode = mode

        if mode == MODE_OFF:
            self._stop_calling(ACTION_OFF)
            await self._command_done()
        elif self._action == ACTION_OFF:
            self._action = ACTION_IDLE

        self._publish_state()

    async def handle_temperature_command(self, _topic: str, payload: str) -> None:
        """Handle target temperature command from HA.

        Args:
            _topic: MQTT topic (unused).
            payload: New target temperature string.
        """
        try:
            temp = float(payload)
        except (ValueError, TypeError):
            _LOGGER.warning("Invalid temperature value: %s", payload)
            return

        temp = max(self._min_temperature, min(self._max_temperature, temp))
        _LOGGER.info("Thermostat %s target temperature set to %.1f°C", self._id, temp)
        self._target_temperature = temp
        self._evaluate()
        self._publish_state()

    # -- Sensor update -------------------------------------------------------

    def update_sensor_temperature(self, sensor_id: str, temperature: float) -> None:
        """Update temperature reading from a specific sensor.

        Called by TemplateManager when a matching sensor event arrives.
        When multiple sensors are configured, the average of all available
        readings is used as the current temperature.

        Args:
            sensor_id: The sensor entity ID that reported.
            temperature: Current temperature in °C.
        """
        self._sensor_readings[sensor_id] = temperature

        # Compute average of all available sensor readings
        readings = [v for v in self._sensor_readings.values() if v is not None]
        if readings:
            self._current_temperature = sum(readings) / len(readings)
            if len(self._sensor_ids) > 1:
                _LOGGER.debug(
                    "Thermostat %s: sensor %s=%.1f°C, average=%.1f°C (%d/%d sensors)",
                    self._id, sensor_id, temperature,
                    self._current_temperature, len(readings), len(self._sensor_ids),
                )
        else:
            self._current_temperature = None

        self._evaluate()
        self._publish_state()

    # -- Control logic -------------------------------------------------------

    def _evaluate(self) -> None:
        """Evaluate thermostat logic and control output.

        Uses bang-bang (hysteresis) control:
        - Turn ON when temp drops below (target - hysteresis)
        - Turn OFF when temp rises above (target + hysteresis)

        A command is sent when the action changes; a remote output is also
        sent its command again whenever it reports another state.
        """
        if self._stopped:
            return
        if self._mode == MODE_OFF:
            if self._action != ACTION_OFF:
                self._stop_calling(ACTION_OFF)
            else:
                self._resend_to_remote_output()
            return

        if self._current_temperature is None:
            return

        low = self._target_temperature - self._hysteresis
        high = self._target_temperature + self._hysteresis

        if self._first_reading_timer is not None:
            # The heater was on before this first temperature: go on until it
            # is warm enough.
            if self._current_temperature >= high:
                self._stop_calling(ACTION_IDLE)
                return
            self._forget_first_reading()
            if self._output.state == ON:
                self._action = ACTION_HEATING

        if self._current_temperature <= low:
            if self._action != ACTION_HEATING:
                self._action = ACTION_HEATING
                self._send()
                _LOGGER.debug(
                    "Thermostat %s: %.1f°C <= %.1f°C (low), heating ON",
                    self._id, self._current_temperature, low,
                )
                return
        elif self._current_temperature >= high and self._action != ACTION_IDLE:
            self._stop_calling(ACTION_IDLE)
            _LOGGER.debug(
                "Thermostat %s: %.1f°C >= %.1f°C (high), heating OFF",
                self._id, self._current_temperature, high,
            )
            return
        self._resend_to_remote_output()

    def _resend_to_remote_output(self) -> None:
        """Send a remote output the state it is to have when it reports another.

        A command to a remote device can be lost on the way; a local relay
        switched by hand keeps its state. Nothing is sent while a command is
        still on its way or the device is away: its return pays an owed OFF.
        """
        if not getattr(self._output, "is_remote", False) or not getattr(self._output, "available", True):
            return
        if self._command is not None and not self._command.done():
            return
        want_on = self._heat_wanted()
        if (self._output.state == ON) == want_on:
            return
        _LOGGER.info(
            "Thermostat %s: remote output %s is %s, sending it %s again",
            self._id, self._output.id, self._output.state, ON if want_on else OFF,
        )
        self._send()

    @property
    def calls_for_heat(self) -> bool:
        """Whether it needs its output on, or cannot tell yet and found it on."""
        return self._action == ACTION_HEATING or self._first_reading_timer is not None

    def _wanted_elsewhere(self) -> bool:
        return any(other.calls_for_heat for other in self.sharing())

    def _heat_wanted(self) -> bool:
        """Whether this thermostat or another one with the same output calls for heat."""
        return self.calls_for_heat or self._wanted_elsewhere()

    def _stop_calling(self, action: str) -> None:
        """Call for heat no more; the last one to do so turns the output off."""
        self._action = action
        self._forget_first_reading()
        if not self._wanted_elsewhere():
            self._send()

    def _send(self) -> None:
        """Turn the output on or off, as the thermostats that share it need it then.

        After every command to it that is on its way, whoever sent it.
        """
        before = {
            t._command for t in (self, *self.sharing()) if t._command is not None and not t._command.done()
        }

        async def send() -> None:
            if before:
                await asyncio.wait(before, timeout=COMMAND_LIMIT_S)
            # Again while another came to want something else meanwhile, who may
            # not have waited for this one: a removed thermostat is not among
            # those that share the output any more.
            while True:
                wanted = self._heat_wanted()
                await (self._turn_output_on() if wanted else self._turn_output_off())
                if wanted == self._heat_wanted():
                    return

        self._command = asyncio.ensure_future(send())

    async def _command_done(self) -> None:
        """Wait for the last command, but not for ever."""
        if self._command is not None and not self._command.done():
            await asyncio.wait({self._command}, timeout=COMMAND_LIMIT_S)

    def find_heating(self) -> None:
        """Look whether the output is on already, as after a restart, before anything called for heat.

        Then it stays on until the first temperature decides, or until none came in time.
        """
        if self._mode != MODE_HEAT or self._output.state != ON or any(t.is_heating for t in self.sharing()):
            return
        self._first_reading_timer = asyncio.get_event_loop().call_later(
            FIRST_READING_LIMIT_S, self._on_no_first_reading
        )

    def _on_no_first_reading(self) -> None:
        _LOGGER.warning(
            "Thermostat %s: no temperature within %.0f s, not keeping output %s on",
            self._id, FIRST_READING_LIMIT_S, self._output.id,
        )
        self._stop_calling(ACTION_IDLE)

    def _forget_first_reading(self) -> None:
        if self._first_reading_timer is not None:
            self._first_reading_timer.cancel()
            self._first_reading_timer = None

    async def _turn_output_on(self) -> None:
        """Turn the heating output ON."""
        try:
            await self._output.async_turn_on()
        except Exception as err:
            _LOGGER.error("Failed to turn on output %s: %s", self._output.id, err)

    async def _turn_output_off(self) -> None:
        """Turn the heating output OFF."""
        try:
            await self._output.async_turn_off()
        except Exception as err:
            _LOGGER.error("Failed to turn off output %s: %s", self._output.id, err)

    # -- MQTT state publishing -----------------------------------------------

    def _publish_state(self) -> None:
        """Publish current thermostat state to MQTT."""
        payload: dict[str, Any] = {
            "mode": self._mode,
            "action": self._action,
            "target_temperature": self._target_temperature,
        }
        if self._current_temperature is not None:
            payload["current_temperature"] = round(self._current_temperature, 1)

        self._message_bus.send_message(
            topic=self._state_topic,
            payload=payload,
            retain=True,
        )

    # -- Lifecycle -----------------------------------------------------------

    async def start(self) -> None:
        """Start MQTT command subscriptions."""
        await self._message_bus.subscribe_and_listen(
            self._cmd_mode_topic, self.handle_mode_command
        )
        await self._message_bus.subscribe_and_listen(
            self._cmd_temp_topic, self.handle_temperature_command
        )
        self._publish_state()
        _LOGGER.info("Thermostat %s started", self._id)

    def rebind_outputs(self, resolve: Callable[[Any], Any]) -> None:
        """Swap the controlled output for the one registered now under its id.

        Args:
            resolve: Maps the held object to the current one (an output reload
                rebuilds outputs and groups as new objects).
        """
        self._output = resolve(self._output)

    @property
    def is_heating(self) -> bool:
        """Whether it knows it needs its output on."""
        return self._action == ACTION_HEATING

    @property
    def output(self) -> Any:
        """The output it controls."""
        return self._output

    def take_over(self, old: BoneIOThermostat) -> bool:
        """Carry on the heating of ``old``, which is stopped, without switching the relay.

        Returns:
            False when ``old``'s output is to be turned off instead: another
            one is controlled now, the mode is off, or no sensor kept from
            before says how warm it is.
        """
        if self._output.id != old._output.id:
            return False
        self._forget_first_reading()
        self._sensor_readings = {s: t for s, t in old._sensor_readings.items() if s in self._sensor_ids}
        self._action = ACTION_OFF if self._mode == MODE_OFF else ACTION_IDLE
        if self._sensor_readings:
            self._current_temperature = sum(self._sensor_readings.values()) / len(self._sensor_readings)
        if self._mode == MODE_OFF or self._current_temperature is None:
            return False
        if old.is_heating:
            self._action = ACTION_HEATING
        self._evaluate()
        return True

    async def turn_off_leftovers(self) -> None:
        """Turn off a heater a restart brought back on while the mode is off."""
        if self._mode == MODE_OFF and self._output.state == ON:
            if self._wanted_elsewhere():
                return
            _LOGGER.warning("Thermostat %s is off but output %s is on, turning it off", self._id, self._output.id)
            self._send()
            await self._command_done()

    async def release(self) -> None:
        """Turn off the output if the thermostat, stopped now, left it on and no other needs it."""
        if self.calls_for_heat:
            self._stop_calling(ACTION_OFF)
            await self._command_done()

    async def stop(self) -> None:
        """Stop for good: no more commands to the output, the last one carried out.

        The output stays as it is, for :meth:`release` or a successor.
        """
        self._stopped = True
        await self._command_done()
        try:
            await self._message_bus.unsubscribe_and_stop_listen(self._cmd_mode_topic, self.handle_mode_command)
            await self._message_bus.unsubscribe_and_stop_listen(
                self._cmd_temp_topic, self.handle_temperature_command
            )
        except Exception:
            pass
        _LOGGER.info("Thermostat %s stopped", self._id)
