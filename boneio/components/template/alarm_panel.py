"""BoneIO Alarm Control Panel — zone-based alarm system.

Monitors input zones, manages arm/disarm state machine with timers,
and controls output devices (siren, notification, etc.) on trigger.

Exposed to Home Assistant as ``alarm_control_panel`` entity via MQTT
autodiscovery.  Code validation is delegated to HA (``REMOTE_CODE``).
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from boneio.const import ALARM_CONTROL_PANEL, ON, STATE
from boneio.core.cause import caused
from boneio.core.state.manager import ALARM_PHASE_SECTION

if TYPE_CHECKING:
    from boneio.components.output.basic import BasicOutput
    from boneio.core.events.bus import EventBus
    from boneio.core.manager.inputs import InputManager
    from boneio.core.messaging.basic import MessageBus
    from boneio.core.state.manager import StateManager

_LOGGER = logging.getLogger(__name__)

# HA alarm states
DISARMED = "disarmed"
ARMING = "arming"
ARMED_HOME = "armed_home"
ARMED_AWAY = "armed_away"
ARMED_NIGHT = "armed_night"
PENDING = "pending"
TRIGGERED = "triggered"

# HA alarm commands (received from HA)
CMD_ARM_HOME = "ARM_HOME"
CMD_ARM_AWAY = "ARM_AWAY"
CMD_ARM_NIGHT = "ARM_NIGHT"
CMD_DISARM = "DISARM"
CMD_TRIGGER = "TRIGGER"

# Output types
OUTPUT_SIREN = "siren"
OUTPUT_NOTIFICATION = "notification"
OUTPUT_LIGHT = "light"
OUTPUT_CUSTOM = "custom"

# Outcome of a command that needed a code; the web API maps these to HTTP.
CODE_OK = "ok"
CODE_INVALID = "invalid_code"
CODE_MISSING = "code_required"
CODE_LOCKED = "locked"

# Wrong-code throttling (PLAN_OSDP §7.2 pt 1). A four-digit PIN is 10 000
# guesses; unthrottled, a script over the API or MQTT runs through them in
# minutes. After this many wrong codes in a row every code is refused, the
# right one included, for a pause that doubles with each further run of
# failures. It throttles and never locks for good — the same rule as
# webui/rate_limit.py: the worst a guesser can do is make the owner wait.
CODE_MAX_FAILURES = 5
CODE_LOCKOUT_BASE_S = 30.0
CODE_LOCKOUT_MAX_S = 900.0

# How often a triggered alarm looks whether an output on another device that
# missed its ON can be reached again.
REMOTE_RETRY_S = 5.0

# Input wiring types
NORMALLY_CLOSED = "normally_closed"
NORMALLY_OPEN = "normally_open"


class ZoneInput:
    """A single input within an alarm zone with wiring type.

    Args:
        input_id: Input entity ID to monitor.
        wiring: Wiring type — 'normally_closed' (default) or 'normally_open'.
            - normally_closed (NC): contact sensor, door, gate — closed circuit = safe,
              open circuit = alarm.  GPIO _state=True means closed (safe).
            - normally_open (NO): PIR motion sensor — open circuit = safe,
              closed circuit = alarm.  GPIO _state=True means closed (alarm).
        source: 'local' (default) for GPIO inputs, 'remote' for inputs from remote devices.
        on_disconnect: Behavior when remote device loses connection.
            'ignore' (default) — skip this sensor, 'trigger' — treat as alarm trigger.
    """

    def __init__(
        self,
        input_id: str,
        wiring: str = NORMALLY_CLOSED,
        source: str = "local",
        on_disconnect: str = "ignore",
    ) -> None:
        self.input_id = input_id
        self.wiring = wiring
        self.source = source
        self.on_disconnect = on_disconnect

    @property
    def is_remote(self) -> bool:
        """Check if this input is from a remote device."""
        return self.source == "remote"

    def is_triggered(self, gpio_state: bool) -> bool:
        """Check if this input is in alarm-triggering state.

        Args:
            gpio_state: Raw GPIO state (True = pressed/closed circuit).

        Returns:
            True if the input should trigger the alarm.
        """
        if self.wiring == NORMALLY_CLOSED:
            # NC: closed = safe, open = alarm → trigger when NOT pressed
            return not gpio_state
        else:
            # NO: open = safe, closed = alarm → trigger when pressed
            return gpio_state


class AlarmZone:
    """A zone groups inputs and defines which arm modes activate them.

    Args:
        name: Human-readable zone name.
        inputs: List of ZoneInput objects to monitor.
        arm_modes: List of arm modes where this zone is active.
        entry_delay: Whether this zone uses entry delay before triggering.
    """

    def __init__(
        self,
        name: str,
        inputs: list[ZoneInput],
        arm_modes: list[str],
        entry_delay: bool = False,
    ) -> None:
        self.name = name
        self.inputs = inputs
        self.input_ids = [zi.input_id for zi in inputs]
        self.arm_modes = arm_modes
        self.entry_delay = entry_delay

    def get_zone_input(self, input_id: str) -> ZoneInput | None:
        """Get ZoneInput by input_id.

        Args:
            input_id: Input entity ID.

        Returns:
            ZoneInput or None if not found.
        """
        for zi in self.inputs:
            if zi.input_id == input_id:
                return zi
        return None

    def is_active_in_mode(self, mode: str) -> bool:
        """Check if this zone is active in the given arm mode.

        Args:
            mode: Current alarm arm mode.

        Returns:
            True if the zone should be monitored in this mode.
        """
        return mode in self.arm_modes


class AlarmOutput:
    """An output controlled by the alarm panel.

    Args:
        output: The physical output (relay) to control.
        output_type: Type of output (siren, notification, light, custom).
    """

    def __init__(self, output: BasicOutput, output_type: str = OUTPUT_SIREN) -> None:
        self.output = output
        self.output_type = output_type
        #: No output has its id any more. It is only turned off, if this alarm turned it on.
        self.gone = False


class AlarmPinCode:
    """A named PIN code for alarm arming/disarming.

    Stores the code as a SHA-256 hex digest so plain-text PINs are never
    kept in memory or written to YAML.  If the supplied *code_or_hash* is
    shorter than 64 hex characters it is treated as a plain-text PIN and
    hashed automatically.

    Args:
        name: User name (used in logs to identify who armed/disarmed).
        code_or_hash: Plain-text PIN **or** pre-computed SHA-256 hex digest.
    """

    def __init__(self, name: str, code_or_hash: str) -> None:
        self.name = name
        if self._is_sha256(code_or_hash):
            self._hash = code_or_hash
        else:
            self._hash = self.hash_code(code_or_hash)

    @property
    def code_hash(self) -> str:
        """Return the stored SHA-256 hex digest."""
        return self._hash

    def verify(self, plain_code: str) -> bool:
        """Check a plain-text PIN against the stored hash.

        Args:
            plain_code: The PIN entered by the user.

        Returns:
            True if the PIN matches.
        """
        # Constant-time: `==` on the digests leaks, through timing, how much of
        # a guess matched (PLAN_OSDP §7.2 pt 3).
        return hmac.compare_digest(self._hash, self.hash_code(plain_code))

    @staticmethod
    def hash_code(plain: str) -> str:
        """Compute SHA-256 hex digest of a plain-text PIN.

        Args:
            plain: Plain-text PIN string.

        Returns:
            64-character lowercase hex digest.
        """
        return hashlib.sha256(plain.encode()).hexdigest()

    @staticmethod
    def _is_sha256(value: str) -> bool:
        """Check whether *value* looks like a SHA-256 hex digest."""
        return len(value) == 64 and all(c in '0123456789abcdef' for c in value.lower())


class BoneIOAlarmPanel:
    """Zone-based alarm control panel with state machine.

    Args:
        id: Unique alarm panel identifier.
        name: Human-readable name for HA.
        message_bus: MessageBus for MQTT communication.
        event_bus: EventBus for internal events.
        topic_prefix: MQTT topic prefix.
        zones: List of AlarmZone definitions.
        outputs: List of AlarmOutput definitions.
        input_manager: InputManager for checking input states before arming.
        codes: List of AlarmPinCode for multi-user PIN authentication.
        code_arm_required: Whether a code is required to arm (not just disarm).
        allow_frontend_control: Whether the boneIO frontend can arm/disarm.
        arming_time_s: Seconds to wait in arming state before armed.
        delay_time_s: Seconds to wait in pending state before triggered.
        trigger_time_s: Seconds the alarm stays triggered before auto-disarm.
        area: Optional area ID for HA sub-device.
    """

    def __init__(
        self,
        id: str,
        name: str,
        message_bus: MessageBus,
        event_bus: EventBus,
        topic_prefix: str,
        zones: list[AlarmZone],
        outputs: list[AlarmOutput],
        input_manager: InputManager | None = None,
        codes: list[AlarmPinCode] | None = None,
        code_arm_required: bool = False,
        allow_frontend_control: bool = False,
        arming_time_s: float = 30.0,
        delay_time_s: float = 30.0,
        trigger_time_s: float = 300.0,
        area: str | None = None,
        state_manager: StateManager | None = None,
    ) -> None:
        self._id = id
        self._name = name
        self._message_bus = message_bus
        self._event_bus = event_bus
        self._topic_prefix = topic_prefix
        self._zones = zones
        self._outputs = outputs
        #: The id and type of every output the configuration names, also of one that is not there.
        self.named_outputs = [(o.output.id, o.output_type) for o in outputs]
        self._input_manager = input_manager
        self._codes = codes or []
        self._code_arm_required = code_arm_required
        self._allow_frontend_control = allow_frontend_control
        self._arming_time_s = arming_time_s
        self._delay_time_s = delay_time_s
        self._trigger_time_s = trigger_time_s
        self._area = area
        self._state_manager = state_manager

        # State — restore from persisted state if available
        restored = self._restore_state()
        self._state = restored or DISARMED
        self._pending_arm_mode: str | None = None
        self._arming_started_at: float | None = None

        # Timers
        self._arming_timer: asyncio.TimerHandle | None = None
        self._delay_timer: asyncio.TimerHandle | None = None
        self._trigger_timer: asyncio.TimerHandle | None = None

        # MQTT topics
        self._state_topic = f"{topic_prefix}/alarm/{id}/{STATE}"
        self._cmd_topic = f"{topic_prefix}/cmd/alarm/{id}/set"
        self._attributes_topic = f"{topic_prefix}/alarm/{id}/attributes"
        # The "codes locked" binary_sensor in HA, for automations.
        self._code_lock_topic = f"{topic_prefix}/alarm/{id}/code_lock"

        # Track triggered inputs for logging
        self._triggered_zone: str | None = None
        self._triggered_input: str | None = None
        # Whether this alarm turned its outputs on and has not turned them off.
        self._outputs_on = False
        # The outputs among them that are on by its doing.
        self._turned_on: set[str] = set()
        # The outputs whose ON was not carried out, or whose device was away.
        self._missed: set[str] = set()
        # Turns on those of them that are on another device.
        self._retry: asyncio.Future | None = None
        # Stopped for good: another object may have this id by now, so this
        # one changes, stores and publishes no state any more.
        self._stopped = False
        # Being turned off: goes on when the command that asked is cancelled.
        self._turning_off: asyncio.Future | None = None
        #: Whether another alarm sounds an output, set by their manager.
        self.sounds_elsewhere: Callable[[str], bool] = lambda _output_id: False
        #: Saves an output that is not in the configuration as off, set by their manager.
        self.leave_off: Callable[[str], None] = lambda _output_id: None

        # Wrong-code throttling. One counter for the panel, whatever the code
        # came through — HA, the web UI, a keypad — so switching paths does
        # not buy a guesser a fresh allowance.
        self._code_failures = 0
        self._code_lockouts = 0
        self._code_locked_until: float | None = None
        self._code_unlock_timer: asyncio.TimerHandle | None = None

        _LOGGER.info(
            "Initialized BoneIOAlarmPanel: id=%s, zones=%d, outputs=%d, "
            "codes=%d, arming=%.0fs, delay=%.0fs, trigger=%.0fs",
            id, len(zones), len(outputs), len(self._codes),
            arming_time_s, delay_time_s, trigger_time_s,
        )

    # -- Properties ----------------------------------------------------------

    @property
    def id(self) -> str:
        """Get alarm panel ID."""
        return self._id

    @property
    def name(self) -> str:
        """Get alarm panel name."""
        return self._name

    @property
    def area(self) -> str | None:
        """Get area ID."""
        return self._area

    @property
    def state(self) -> str:
        """Get current alarm state."""
        return self._state

    @property
    def zones(self) -> list[AlarmZone]:
        """Get alarm zones."""
        return self._zones

    @property
    def outputs(self) -> list[AlarmOutput]:
        """The alarm outputs that are there."""
        return [o for o in self._outputs if not o.gone]

    @property
    def missing_outputs(self) -> list[str]:
        """The ids of the outputs the configuration names and that are not there."""
        there = {o.output.id for o in self.outputs}
        return [output_id for output_id, _ in self.named_outputs if output_id not in there]

    @property
    def codes(self) -> list[AlarmPinCode]:
        """Get configured PIN codes."""
        return self._codes

    @property
    def code_arm_required(self) -> bool:
        """Whether a code is required to arm the alarm."""
        return self._code_arm_required

    @property
    def allow_frontend_control(self) -> bool:
        """Whether the boneIO frontend is allowed to arm/disarm this alarm."""
        return self._allow_frontend_control

    @property
    def arming_remaining_s(self) -> float | None:
        """Seconds remaining until arming completes, or None if not arming."""
        if self._state != ARMING or self._arming_started_at is None:
            return None
        elapsed = time.monotonic() - self._arming_started_at
        remaining = self._arming_time_s - elapsed
        return max(0.0, round(remaining, 1))

    @property
    def code_failed_attempts(self) -> int:
        """Wrong codes entered in a row since the last right one."""
        return self._code_failures

    @property
    def code_locked_remaining_s(self) -> float | None:
        """Seconds until codes are checked again, or None when not locked."""
        if self._code_locked_until is None:
            return None
        remaining = self._code_locked_until - time.monotonic()
        if remaining <= 0:
            return None
        return round(remaining, 1)

    # -- State persistence ----------------------------------------------------

    _PERSIST_ATTR_TYPE = ALARM_CONTROL_PANEL

    # Only these stable states are worth persisting (not transient arming/pending/triggered)
    _PERSISTABLE_STATES = {DISARMED, ARMED_HOME, ARMED_AWAY, ARMED_NIGHT}

    def _persist_state(self) -> None:
        """Save the armed state when it changed; at once, or a power cut starts the house disarmed."""
        if self._state_manager is None or self._stopped:
            return
        if self._state in self._PERSISTABLE_STATES and self._state != self._state_manager.get(
            attr_type=self._PERSIST_ATTR_TYPE, attr=self._id
        ):
            self._state_manager.save_attribute(
                attr_type=self._PERSIST_ATTR_TYPE,
                attribute=self._id,
                value=self._state,
            )
            self._state_manager.write_now()

    def _restore_state(self) -> str | None:
        """Restore alarm state from disk.

        Returns:
            Persisted state string or None if nothing saved.
        """
        if self._state_manager is None:
            return None
        restored = self._state_manager.get(
            attr_type=self._PERSIST_ATTR_TYPE,
            attr=self._id,
        )
        if restored and restored in self._PERSISTABLE_STATES:
            _LOGGER.info("Alarm %s: restored state '%s' from disk", self._id, restored)
            return restored
        return None

    # The phase of a pending or triggered alarm is kept beside the armed state,
    # not in its place: an application that does not know it starts armed.

    def _stored_state(self) -> str:
        """The armed state on disk, which a pending or triggered alarm still belongs to."""
        return self._state_manager.get(attr_type=self._PERSIST_ATTR_TYPE, attr=self._id) or DISARMED

    def _keep_phase(self, phase: str, outputs: list[str]) -> None:
        """Store that the alarm is pending or triggered, and which outputs it turns on.

        Returns before it is on disk: no relay waits for that.
        """
        if self._state_manager is None or self._stopped:
            return
        value = {"phase": phase, "armed": self._stored_state(), "outputs": outputs}
        if self._state_manager.get(attr_type=ALARM_PHASE_SECTION, attr=self._id) == value:
            return
        self._state_manager.save_attribute(attr_type=ALARM_PHASE_SECTION, attribute=self._id, value=value)
        self._state_manager.write_now()

    def _keep_triggered(self) -> None:
        """Store that the alarm is triggered, with its outputs, those gone while it has them on and those missing since a restart."""
        stored = self._state_manager.get(attr_type=ALARM_PHASE_SECTION, attr=self._id) if self._state_manager else None
        own = [o.output.id for o in self._outputs if not o.gone or o.output.id in self._turned_on]
        self._keep_phase(TRIGGERED, own + self._still_missing(stored))

    def _forget_phase(self) -> None:
        """Store that nothing goes on any more; with it goes whatever state was saved just before.

        What it had on before a restart and is missing since is left off too:
        nothing is held of that, which could be turned off.
        """
        if self._state_manager is None or self._stopped:
            return
        stored = self._state_manager.get(attr_type=ALARM_PHASE_SECTION, attr=self._id)
        if stored is None:
            return
        for output_id in self._still_missing(stored):
            self.leave_off(output_id)
        self._state_manager.del_attribute(attr_type=ALARM_PHASE_SECTION, attribute=self._id)
        self._state_manager.write_now()

    def _still_missing(self, stored: Any) -> list[str]:
        """The outputs of a stored phase that are not there and were not since this alarm was built."""
        outputs = stored.get("outputs") if isinstance(stored, dict) else None
        held = {o.output.id for o in self._outputs}
        return [i for i in outputs or [] if i in self.missing_outputs and i not in held]

    # -- PIN code validation -------------------------------------------------

    def _validate_code(self, code: str | None, action: str) -> tuple[str, str | None]:
        """Validate a PIN code against configured codes, with throttling.

        Args:
            code: The PIN code to validate (None if not provided).
            action: The action being performed (for logging).

        Returns:
            Tuple of (outcome, user_name): outcome is CODE_OK, CODE_MISSING,
            CODE_INVALID or CODE_LOCKED. If no codes are configured, always
            (CODE_OK, None).
        """
        if not self._codes:
            return CODE_OK, None

        # Refused unchecked while locked — checking would let a guesser keep
        # going and only hide which guess was right.
        locked_s = self.code_locked_remaining_s
        if locked_s is not None:
            _LOGGER.warning(
                "Alarm %s: %s rejected — codes locked for %.0fs after %d wrong codes",
                self._id, action, locked_s, self._code_failures,
            )
            return CODE_LOCKED, None

        if not code:
            # Not a guess, so not counted: HA sends a bare command when the
            # user taps a button before typing anything.
            _LOGGER.warning("Alarm %s: %s rejected — no code provided", self._id, action)
            return CODE_MISSING, None

        for pin in self._codes:
            if pin.verify(str(code)):
                if self._code_failures:
                    self._code_failures = 0
                    self._code_lockouts = 0
                    self._code_locked_until = None
                    self._publish_attributes()
                return CODE_OK, pin.name

        self._code_failures += 1
        _LOGGER.warning(
            "Alarm %s: %s rejected — invalid code (%d in a row)",
            self._id, action, self._code_failures,
        )
        if self._code_failures % CODE_MAX_FAILURES == 0:
            lock_s = min(CODE_LOCKOUT_MAX_S, CODE_LOCKOUT_BASE_S * (2 ** self._code_lockouts))
            self._code_lockouts += 1
            self._code_locked_until = time.monotonic() + lock_s
            _LOGGER.warning(
                "Alarm %s: %d wrong codes in a row — codes locked for %.0fs",
                self._id, self._code_failures, lock_s,
            )
            self._publish_code_lock(True)
            self._schedule_code_unlock(lock_s)
            self._publish_attributes()
            return CODE_LOCKED, None
        self._publish_attributes()
        return CODE_INVALID, None

    def _publish_code_lock(self, locked: bool) -> None:
        """Publish the "codes locked" binary_sensor state (retained)."""
        self._message_bus.send_message(
            topic=self._code_lock_topic,
            payload="ON" if locked else "OFF",
            retain=True,
        )

    def _schedule_code_unlock(self, delay_s: float) -> None:
        """Turn the binary_sensor off again when the lockout runs out.

        The lockout itself needs no timer — it is a deadline checked on the
        next code — but HA only learns it ended if something says so.
        """
        if self._code_unlock_timer is not None:
            self._code_unlock_timer.cancel()
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        with caused(None):  # what a timer fires later is caused by nothing
            self._code_unlock_timer = loop.call_later(delay_s, self._on_code_unlock)

    def _on_code_unlock(self) -> None:
        """Lockout over: tell HA, and refresh the attributes it reads."""
        self._code_unlock_timer = None
        _LOGGER.info("Alarm %s: code lockout ended", self._id)
        self._publish_code_lock(False)
        self._publish_attributes()

    # -- MQTT command handler ------------------------------------------------

    async def handle_command(self, _topic: str, payload: str) -> str:
        """Handle alarm command from HA.

        Payload can be a plain command string (ARM_HOME, DISARM, etc.)
        or a JSON object with 'action' and optional 'code' fields:
        {"action": "DISARM", "code": "1234"}

        Args:
            _topic: MQTT topic (unused).
            payload: Command string or JSON payload.

        Returns:
            CODE_OK when the command was accepted, otherwise why the code was
            refused (CODE_MISSING, CODE_INVALID, CODE_LOCKED). MQTT ignores
            it; the web API turns it into a status code.
        """
        code: str | None = None
        command: str

        # Try to parse as JSON first (HA sends JSON with code)
        try:
            data = json.loads(payload)
            if isinstance(data, dict):
                command = str(data.get("action", data.get("command", ""))).strip().upper()
                code = data.get("code")
            else:
                command = payload.strip().upper()
        except (json.JSONDecodeError, ValueError):
            command = payload.strip().upper()

        _LOGGER.info("Alarm %s received command: %s (current state: %s)",
                      self._id, command, self._state)

        if command == CMD_DISARM:
            outcome, user_name = self._validate_code(code, "DISARM")
            if outcome != CODE_OK:
                return outcome
            if user_name:
                _LOGGER.info("Alarm %s disarmed by %s", self._id, user_name)
            await self._disarm()
        elif command in (CMD_ARM_HOME, CMD_ARM_AWAY, CMD_ARM_NIGHT):
            if self._code_arm_required:
                outcome, user_name = self._validate_code(code, command)
                if outcome != CODE_OK:
                    return outcome
                if user_name:
                    _LOGGER.info("Alarm %s armed (%s) by %s", self._id, command, user_name)
            target = {
                CMD_ARM_HOME: ARMED_HOME,
                CMD_ARM_AWAY: ARMED_AWAY,
                CMD_ARM_NIGHT: ARMED_NIGHT,
            }[command]
            await self._arm(target)
        elif command == CMD_TRIGGER:
            await self._trigger("manual", "manual")
        else:
            _LOGGER.warning("Unknown alarm command: %s", command)
        return CODE_OK

    # -- Input event handler -------------------------------------------------

    def on_input_event(self, input_id: str, event_type: str) -> None:
        """Handle input sensor event (pressed/released).

        Called by TemplateManager when a monitored input fires.
        Checks the ZoneInput wiring type to determine if this event
        should trigger the alarm.

        Args:
            input_id: The input entity ID that fired.
            event_type: Event type (e.g. 'pressed', 'released').
        """
        if self._state == DISARMED:
            return

        if self._state in (ARMING, PENDING, TRIGGERED):
            return

        # Determine GPIO state from event_type
        gpio_state = event_type.lower() in ("pressed", "single", "double", "long")

        # Check if any active zone contains this input and if it triggers
        for zone in self._zones:
            zone_input = zone.get_zone_input(input_id)
            if zone_input is None:
                continue
            if not zone.is_active_in_mode(self._state):
                continue
            if not zone_input.is_triggered(gpio_state):
                continue

            _LOGGER.warning(
                "Alarm %s: zone '%s' triggered by input %s "
                "(event: %s, wiring: %s)",
                self._id, zone.name, input_id, event_type,
                zone_input.wiring,
            )

            if zone.entry_delay:
                self._enter_pending(zone.name, input_id)
            else:
                asyncio.ensure_future(self._trigger(zone.name, input_id))
            return

    # -- State machine -------------------------------------------------------

    def _check_zones_clear(self, target_mode: str) -> list[dict[str, str]]:
        """Check if all inputs in zones active for target_mode are safe.

        Reads live GPIO state (not cached _state) for local inputs.
        For remote inputs, uses cached _state and checks device connectivity.
        Uses ZoneInput.is_triggered() to respect NC/NO wiring type.

        Args:
            target_mode: The target armed state to check zones for.

        Returns:
            List of dicts with 'zone', 'input_id', 'input_name', 'wiring'
            for each input in alarm-triggering state.  Empty list means clear.
        """
        from boneio.hardware.gpio.input import get_gpio_manager

        blocking: list[dict[str, str]] = []
        if self._input_manager is None:
            return blocking

        gpio_manager = get_gpio_manager(loop=asyncio.get_event_loop())
        all_inputs = self._input_manager.get_all_inputs()
        for zone in self._zones:
            if not zone.is_active_in_mode(target_mode):
                continue
            for zone_input in zone.inputs:
                inp = all_inputs.get(zone_input.input_id)

                if zone_input.is_remote:
                    # Remote input — check connectivity and cached state
                    if inp is None:
                        # Remote input not registered at all
                        if zone_input.on_disconnect == "trigger":
                            blocking.append({
                                "zone": zone.name,
                                "input_id": zone_input.input_id,
                                "input_name": zone_input.input_id,
                                "wiring": zone_input.wiring,
                            })
                            _LOGGER.warning(
                                "Alarm %s: remote input %s not found, on_disconnect=trigger → blocking",
                                self._id, zone_input.input_id,
                            )
                        else:
                            _LOGGER.debug(
                                "Alarm %s: remote input %s not found, on_disconnect=ignore → skipping",
                                self._id, zone_input.input_id,
                            )
                        continue
                    # Use cached _state for remote (no GPIO)
                    gpio_state = getattr(inp, "_state", False)
                    if zone_input.is_triggered(gpio_state):
                        blocking.append({
                            "zone": zone.name,
                            "input_id": zone_input.input_id,
                            "input_name": getattr(inp, "_name", zone_input.input_id),
                            "wiring": zone_input.wiring,
                        })
                else:
                    # Local GPIO input
                    if inp is None:
                        continue
                    # Read live GPIO state instead of cached _state
                    pin = getattr(inp, "_pin", None)
                    inverted = getattr(inp, "_inverted", False)
                    if pin is not None:
                        raw_value = gpio_manager.read_value(pin)
                        gpio_state = not raw_value if not inverted else raw_value
                    else:
                        gpio_state = getattr(inp, "_state", False)
                    if zone_input.is_triggered(gpio_state):
                        blocking.append({
                            "zone": zone.name,
                            "input_id": zone_input.input_id,
                            "input_name": getattr(inp, "_name", zone_input.input_id),
                            "wiring": zone_input.wiring,
                        })
        return blocking

    async def _arm(self, target_mode: str) -> None:
        """Start arming sequence.

        Refuses to arm if any monitored input is currently active (open)
        and publishes the list of blocking inputs to MQTT.

        Args:
            target_mode: The target armed state (armed_home, armed_away, armed_night).
        """
        if self._stopped:
            return
        if self._state == TRIGGERED:
            # It would cancel the timer that ends the siren.
            _LOGGER.warning("Alarm %s: not arming to %s while triggered, disarm it first", self._id, target_mode)
            return
        blocking = self._check_zones_clear(target_mode)
        if blocking:
            names = ", ".join(
                f"{b['input_name']} ({b['zone']})" for b in blocking
            )
            _LOGGER.warning(
                "Alarm %s: arming to %s blocked by active inputs: %s",
                self._id, target_mode, names,
            )
            # Publish blocking inputs as HA entity attributes
            self._publish_attributes(blocking_inputs=blocking)
            # Stay in current state (disarmed) — do not arm
            return

        # Clear any previous blocking info
        self._publish_attributes(blocking_inputs=[])

        self._cancel_all_timers()
        self._forget_phase()
        self._pending_arm_mode = target_mode

        if self._arming_time_s > 0:
            self._state = ARMING
            self._arming_started_at = time.monotonic()
            self._publish_state()
            _LOGGER.info("Alarm %s arming → %s in %.0fs",
                          self._id, target_mode, self._arming_time_s)

            loop = asyncio.get_running_loop()
            with caused(None):
                self._arming_timer = loop.call_later(
                    self._arming_time_s,
                    lambda: asyncio.ensure_future(self._complete_arming()),
                )
        else:
            await self._complete_arming()

    async def _complete_arming(self) -> None:
        """Transition from arming to armed state."""
        if self._pending_arm_mode and not self._stopped:
            self._state = self._pending_arm_mode
            self._pending_arm_mode = None
            self._arming_started_at = None
            _LOGGER.info("Alarm %s armed: %s", self._id, self._state)
            self._publish_state()
            self._persist_state()

    async def _disarm(self) -> None:
        """Disarm the alarm, cancel all timers, turn off outputs."""
        await self._come_to_rest(DISARMED)

    async def _come_to_rest(self, state: str) -> None:
        """End what goes on, turn off outputs and be in ``state``, disarmed or armed."""
        if self._stopped:
            return
        self._cancel_all_timers()
        self._state = state
        self._pending_arm_mode = None
        self._arming_started_at = None
        self._triggered_zone = None
        self._triggered_input = None
        # Before the relays, and both in one write: a power cut in between
        # must not bring back an alarm that ended.
        self._persist_state()
        self._forget_phase()

        self._turning_off = asyncio.ensure_future(self._finish_coming_to_rest())
        await asyncio.shield(self._turning_off)

    async def _finish_coming_to_rest(self) -> None:
        await self._deactivate_outputs()
        self._publish_state()
        _LOGGER.info("Alarm %s: %s", self._id, self._state)

    def _enter_pending(self, zone_name: str, input_id: str) -> None:
        """Enter pending state (entry delay).

        Args:
            zone_name: Name of the zone that triggered.
            input_id: ID of the input that triggered.
        """
        if self._stopped:
            return
        self._state = PENDING
        self._keep_phase(PENDING, [])
        self._triggered_zone = zone_name
        self._triggered_input = input_id
        self._publish_state()

        _LOGGER.info("Alarm %s pending (entry delay %.0fs) — zone '%s', input %s",
                      self._id, self._delay_time_s, zone_name, input_id)

        loop = asyncio.get_running_loop()
        with caused(None):
            self._delay_timer = loop.call_later(
                self._delay_time_s,
                lambda: asyncio.ensure_future(
                    self._trigger(zone_name, input_id)
                ),
            )

    async def _trigger(self, zone_name: str, input_id: str, afterwards: str = DISARMED) -> None:
        """Trigger the alarm — activate outputs.

        Args:
            zone_name: Name of the zone that triggered.
            input_id: ID of the input that triggered.
            afterwards: The state it ends in by itself.
        """
        if self._stopped:
            return
        self._cancel_all_timers()
        self._state = TRIGGERED
        # Before the first relay: that one tells nobody why it is on.
        self._keep_triggered()
        self._triggered_zone = zone_name
        self._triggered_input = input_id
        self._publish_state()

        _LOGGER.warning("Alarm %s TRIGGERED by zone '%s' input %s",
                         self._id, zone_name, input_id)

        # Its end after trigger_time. Armed before the first output is on,
        # so nothing that breaks off in between leaves a siren without an end.
        if self._trigger_time_s > 0:
            loop = asyncio.get_running_loop()
            with caused(None):
                self._trigger_timer = loop.call_later(
                    self._trigger_time_s,
                    lambda: asyncio.ensure_future(self._come_to_rest(afterwards)),
                )
        await self._activate_outputs()

    # -- Output control ------------------------------------------------------

    async def _activate_outputs(self) -> None:
        """Turn on all alarm outputs (siren, notification, etc.).

        A disarm or a stop may come while a relay is being switched: the one
        that then comes on is turned off again, and the rest stays off.
        """
        self._outputs_on = True
        self._missed = set()
        await self._turn_on(self.outputs)

    async def _turn_on(self, alarm_outputs: list[AlarmOutput]) -> None:
        """Turn on these outputs, as long as the alarm is triggered."""
        for alarm_output in alarm_outputs:
            if not self._outputs_on:
                return
            self._turned_on.add(alarm_output.output.id)
            try:
                if await alarm_output.output.async_turn_on():
                    _LOGGER.info("Alarm output %s (%s) activated",
                                  alarm_output.output.id, alarm_output.output_type)
                else:
                    self._missed.add(alarm_output.output.id)
            except Exception as err:
                self._missed.add(alarm_output.output.id)
                _LOGGER.error("Failed to activate alarm output %s: %s",
                               alarm_output.output.id, err)
            finally:
                if not self._outputs_on:
                    await self._turn_off(alarm_output)
            if not self._outputs_on:
                return
        remote = [o.output.id for o in alarm_outputs if getattr(o.output, "is_remote", False) is True]
        for output_id in remote:
            if output_id in self._missed:
                _LOGGER.warning("Alarm %s: output %s did not come on, trying again while triggered", self._id, output_id)
        if remote:
            if self._retry is not None:
                self._retry.cancel()
            self._retry = asyncio.ensure_future(self._reach_remote_outputs())

    async def _reach_remote_outputs(self) -> None:
        """While triggered, turn on again what another device missed, once it is back.

        One whose device is seen away joins those that were missed: it may
        have lost its state. One that is switched off while its device is
        there stays off.
        """
        missed = self._missed
        while self._outputs_on:
            await asyncio.sleep(REMOTE_RETRY_S)
            for alarm_output in self.outputs:
                output = alarm_output.output
                if not self._outputs_on:
                    return
                if getattr(output, "is_remote", False) is not True:
                    continue
                if not output.reachable:
                    missed.add(output.id)
                elif output.id in missed:
                    try:
                        if await output.async_turn_on():
                            missed.discard(output.id)
                            _LOGGER.info("Alarm output %s is back and was turned on", output.id)
                    except Exception as err:  # noqa: BLE001 - told once, above; tried again
                        _LOGGER.debug("Failed to activate alarm output %s: %s", output.id, err)
                    finally:
                        if not self._outputs_on:
                            await self._turn_off(alarm_output)

    async def _deactivate_outputs(self) -> None:
        """Turn off the alarm outputs, up to the one at which it triggers again meanwhile.

        Every siren, and of the others what this alarm turned on: a light may
        be on for another reason.
        """
        self._outputs_on = False
        for alarm_output in self._outputs:
            if self._outputs_on:
                return
            if (alarm_output.gone or alarm_output.output_type != OUTPUT_SIREN) and (
                alarm_output.output.id not in self._turned_on
            ):
                continue
            await self._turn_off(alarm_output)

    async def _turn_off(self, alarm_output: AlarmOutput) -> None:
        """Turn off one output, unless another alarm sounds it: that one turns it off then."""
        self._turned_on.discard(alarm_output.output.id)
        if self.sounds_elsewhere(alarm_output.output.id):
            return
        try:
            while True:
                output = alarm_output.output
                await output.async_turn_off()
                if alarm_output.output is output or self._outputs_on:
                    break  # else the output came back meanwhile, as it was
            _LOGGER.debug("Alarm output %s (%s) deactivated",
                           alarm_output.output.id, alarm_output.output_type)
        except Exception as err:
            self._turned_on.add(alarm_output.output.id)
            _LOGGER.error("Failed to deactivate alarm output %s: %s",
                           alarm_output.output.id, err)

    # -- Timer management ----------------------------------------------------

    def _cancel_all_timers(self) -> None:
        """Cancel all active timers."""
        for timer in (self._arming_timer, self._delay_timer, self._trigger_timer):
            if timer is not None:
                timer.cancel()
        self._arming_timer = None
        self._delay_timer = None
        self._trigger_timer = None

    # -- MQTT state publishing -----------------------------------------------

    def _publish_state(self) -> None:
        """Publish current alarm state to MQTT."""
        if self._stopped:
            return
        self._message_bus.send_message(
            topic=self._state_topic,
            payload=self._state,
            retain=True,
        )
        self._publish_attributes()

    def _publish_attributes(
        self, blocking_inputs: list[dict[str, str]] | None = None,
    ) -> None:
        """Publish JSON attributes to MQTT for HA json_attributes_topic.

        Args:
            blocking_inputs: List of inputs blocking arming (optional override).
        """
        attrs: dict[str, Any] = {
            "triggered_zone": self._triggered_zone,
            "triggered_input": self._triggered_input,
            # For an HA automation that tells someone their PIN is being guessed.
            "code_failed_attempts": self._code_failures,
            "code_locked_s": self.code_locked_remaining_s,
        }
        if blocking_inputs is not None:
            attrs["blocking_inputs"] = blocking_inputs
        self._message_bus.send_message(
            topic=self._attributes_topic,
            payload=json.dumps(attrs),
            retain=True,
        )

    # -- Lifecycle -----------------------------------------------------------

    async def start(self) -> None:
        """Start MQTT command subscription."""
        await self._message_bus.subscribe_and_listen(
            self._cmd_topic, self.handle_command
        )
        self._publish_state()
        # A lockout lives in memory only, so after a restart codes are open —
        # say so, rather than leave a retained ON from before the restart.
        # Started again (a reconnect, a reload), one may be running.
        if self._codes:
            self._publish_code_lock(self.code_locked_remaining_s is not None)
        _LOGGER.info("Alarm panel %s started", self._id)

    def rebind_outputs(self, find: Callable[[str], Any]) -> None:
        """Hold the outputs registered now under the ids the configuration names.

        The alarm keeps its state and timers. An output that was not there
        joins it, and is turned on if the alarm is triggered. One that is gone
        is used no more, but if this alarm turned it on, it is turned off when
        the alarm ends.

        Args:
            find: Gives the output of an id, or None.
        """
        held = {o.output.id: o for o in self._outputs}
        joined = []
        for output_id, output_type in self.named_outputs:
            current, alarm_output = find(output_id), held.get(output_id)
            if current is None:
                if alarm_output is not None and not alarm_output.gone:
                    _LOGGER.warning("Alarm %s: its output %s is gone", self._id, output_id)
                    alarm_output.gone = True
                continue
            if alarm_output is None:
                alarm_output = held[output_id] = AlarmOutput(current, output_type)
                joined.append(alarm_output)
            elif alarm_output.gone:
                alarm_output.gone = False
                joined.append(alarm_output)
            alarm_output.output = current
        # A new list, in the order of the configuration: the one until now may be gone through.
        self._outputs = [held[output_id] for output_id in dict.fromkeys(i for i, _ in self.named_outputs) if output_id in held]
        # An alarm that is just being disarmed still has its outputs on, and must not be stored as triggered.
        if joined and self._outputs_on and self._state == TRIGGERED:
            self._keep_triggered()
            asyncio.ensure_future(self._turn_on(joined))
        elif joined:
            # As at a start: it may come back on from before.
            asyncio.ensure_future(self._turn_off_sirens(joined))

    async def go_on(self) -> None:
        """Go on with what a restart broke off: pending or triggered, each with its full time again.

        A triggered one ends in the state it was in before, disarmed or armed.
        """
        if self._state_manager is None or self._state not in self._PERSISTABLE_STATES:
            return
        stored = self._state_manager.get(attr_type=ALARM_PHASE_SECTION, attr=self._id)
        if stored is None:
            return
        phase = stored.get("phase") if isinstance(stored, dict) else None
        # One that belongs to another state is left from before an application
        # that knew nothing of it.
        if phase not in (PENDING, TRIGGERED) or stored.get("armed") != self._state:
            _LOGGER.warning("Alarm %s: the stored phase does not belong to its state, ignored", self._id)
            self._forget_phase()
        elif phase == PENDING:
            self._enter_pending("restart", "restart")
        else:
            await self._trigger("restart", "restart", afterwards=self._state)

    async def turn_off_leftovers(self) -> None:
        """Turn off the sirens a restart brought back on although the alarm is not triggered."""
        await self._turn_off_sirens(self._outputs)

    async def _turn_off_sirens(self, alarm_outputs: list[AlarmOutput]) -> None:
        for alarm_output in alarm_outputs:
            output = alarm_output.output
            if (
                alarm_output.output_type == OUTPUT_SIREN and not alarm_output.gone and output.state == ON
                and self._state != TRIGGERED
                and not self._outputs_on and not self.sounds_elsewhere(output.id)
            ):
                _LOGGER.warning("Alarm %s: siren %s is on without a cause, turning it off", self._id, output.id)
                await self._turn_off(alarm_output)

    def sounds(self, output_id: str) -> bool:
        """Whether this alarm has the output on; one that is gone it may never have had."""
        return self._outputs_on and any(
            o.output.id == output_id and (not o.gone or output_id in self._turned_on) for o in self._outputs
        )

    async def stop(self, removed: bool = False) -> None:
        """Stop alarm panel for good — cancel timers, turn off outputs and unsubscribe.

        Args:
            removed: The alarm is changed or removed: its sirens are turned
                off then, also those it did not turn on. Otherwise the
                application ends, and what goes on goes on at the next start.
        """
        if removed:
            self._forget_phase()
        self._stopped = True
        self._cancel_all_timers()
        if self._code_unlock_timer is not None:
            self._code_unlock_timer.cancel()
            self._code_unlock_timer = None
        if self._turned_on or removed:
            await self._deactivate_outputs()
        with contextlib.suppress(Exception):
            await self._message_bus.unsubscribe_and_stop_listen(self._cmd_topic, self.handle_command)
        _LOGGER.info("Alarm panel %s stopped", self._id)
