"""Virtual Energy Sensor module.

Creates virtual power/energy or water flow sensors linked to outputs.
When the linked output is ON and available, the sensor calculates
consumption based on configured power_usage or flow_rate.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from boneio.const import ON
from boneio.core.cause import caused
from boneio.models.control import SensorEvent, SensorState

if TYPE_CHECKING:
    from boneio.components.output.basic import BasicOutput
    from boneio.core.events.bus import EventBus
    from boneio.core.messaging.basic import MessageBus
    from boneio.core.state.manager import StateManager

_LOGGER = logging.getLogger(__name__)

# How long to wait, once the broker has the subscription, for a stored total.
# None by then, and none among what the broker had sent, means the counter has
# never been published.
RESTORE_GRACE_SECONDS = 15.0

# Between two readings of an output that is on.
UPDATE_SECONDS = 30.0

# How old the state file may get while a counter runs. A power cut loses at
# most this much of the count; a stop or restart loses nothing.
STORE_SECONDS = 600.0

# Where the totals live in the state file.
STATE_KEY = "virtual_energy"


def _stored_total(value: object) -> float:
    """A total read from the state file; 0 for anything that is not one."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0.0
    return float(value) if math.isfinite(value) and value > 0 else 0.0


class VirtualEnergySensor:
    """Virtual energy/water sensor linked to an output.

    Tracks energy consumption (Wh) or water consumption (L) based on
    configured power_usage (W) or flow_rate (L/h) when the linked output is ON.

    The total is kept in the state file and, retained, on the broker. It only
    grows, so after a restart the larger of the two is the later one: counting
    goes on from there. A reading goes to the broker only once the broker's
    total was heard, or the broker was heard out and had none. Should one
    larger than anything sent since arrive even later, it is the stored one
    and is taken all the same.

    Args:
        id: Unique sensor identifier
        name: Display name for Home Assistant
        output: The output to track
        message_bus: MessageBus for MQTT communication
        loop: Event loop
        topic_prefix: MQTT topic prefix
        sensor_type: 'power' or 'water'
        power_usage: Power consumption in Watts (for sensor_type='power')
        flow_rate: Flow rate in L/h (for sensor_type='water')
        area: Optional area ID for HA sub-device
        state_manager: The state file, which keeps the total
        publishes: Whether the readings reach the broker. When not, nothing
            there can be overwritten and a total in the state file is sent at
            once, to whoever else listens. A stored 0 still waits for the
            broker: it may have been saved before the broker was heard. After
            a power cut the file can be behind the broker, so a smaller total
            may show first.
    """

    def __init__(
        self,
        id: str,
        name: str,
        output: BasicOutput,
        message_bus: MessageBus,
        event_bus: EventBus,
        loop: asyncio.AbstractEventLoop,
        topic_prefix: str,
        sensor_type: str,
        power_usage: float | None = None,
        flow_rate: float | None = None,
        area: str | None = None,
        state_manager: StateManager | None = None,
        publishes: bool = True,
    ):
        self._id = id
        self._name = name
        self._output = output
        self._loop = loop or asyncio.get_running_loop()
        self._message_bus = message_bus
        self._event_bus = event_bus
        self._topic_prefix = topic_prefix
        self._sensor_type = sensor_type
        self._power_usage = power_usage
        self._flow_rate = flow_rate
        self._area = area

        self._virtual_sensors_task = None
        self._restore_task: asyncio.Task | None = None
        self._letting_go: asyncio.Task | None = None

        # Counters, from what the state file held at the start
        self._state_manager = state_manager
        stored = state_manager.get(STATE_KEY, id) if state_manager is not None else None
        stored = stored if isinstance(stored, dict) else {}
        self._stored = {key: _stored_total(stored.get(key)) for key in ("energy", "water")}
        self._energy_consumed_Wh = self._stored["energy"]
        self._water_consumed_L = self._stored["water"]
        # On the monotonic clock: setting the time must not add or take anything.
        self._last_on: float | None = None

        self._publishes = publishes
        # Readings may go out: they cannot take the place of a larger total.
        self._sending = asyncio.Event()
        self._send_once_allowed = False
        # The broker's total was taken; whatever comes on the topic now is our own.
        self._heard = False

        # MQTT topic for this sensor
        self._sensor_topic = f"{topic_prefix}/energy/{id}"

        # Subscribe to restore state from MQTT
        self._subscribe_restore_state()

        _LOGGER.info(
            "Initialized VirtualEnergySensor: id=%s, name=%s, output=%s, type=%s", id, name, output.id, sensor_type
        )

    @property
    def id(self) -> str:
        """Get sensor ID."""
        return self._id

    @property
    def name(self) -> str:
        """Get sensor name."""
        return self._name

    @property
    def output_id(self) -> str:
        """Get linked output ID."""
        return self._output.id

    @property
    def sensor_type(self) -> str:
        """Get sensor type ('power' or 'water')."""
        return self._sensor_type

    @property
    def area(self) -> str | None:
        """Get area ID."""
        return self._area

    @property
    def power_usage(self) -> float | None:
        """Get power usage in Watts."""
        return self._power_usage

    @property
    def flow_rate(self) -> float | None:
        """Get flow rate in L/h."""
        return self._flow_rate

    def rebind_output(self, resolve: Callable[[BasicOutput], BasicOutput]) -> None:
        """Swap the tracked output for the one registered now under its id.

        Tracking reads the output's state; after an output reload the old
        object's state no longer changes, so nothing was counted.

        Args:
            resolve: Maps the held output to the current one.
        """
        self._output = resolve(self._output)

    def start_tracking(self):
        """Start tracking consumption (called when output turns ON)."""
        if self._last_on is None:  # ON while already on keeps the stretch
            self._last_on = time.monotonic()
        if self._virtual_sensors_task is not None and not self._virtual_sensors_task.done():
            return  # Already running
        # The readings go on for as long as the output is on: they are caused by nothing.
        with caused(None):
            self._virtual_sensors_task = self._loop.create_task(self._tracking_loop())
        _LOGGER.debug("Started tracking for virtual sensor %s", self._id)

    def stop_tracking(self):
        """Stop tracking consumption (called when output turns OFF)."""
        # Update one last time before stopping
        self._update_consumption()
        self._last_on = None
        if self._state_manager is not None:
            # The output's own state is saved now too: one write for both.
            self._state_manager.save_attribute(STATE_KEY, self._id, self._totals())

        if self._virtual_sensors_task is not None:
            self._virtual_sensors_task.cancel()
            self._virtual_sensors_task = None

        # Send final state (only if readings may go out)
        if self._sending.is_set():
            self._send_state()
        _LOGGER.debug("Stopped tracking for virtual sensor %s", self._id)

    async def _tracking_loop(self):
        """Periodically update and send state every 30 seconds while output is ON."""
        try:
            # Publishing before the stored total is known would replace it
            # with what was counted since boot. Counted and stored meanwhile:
            # the broker may be away for days.
            while not self._sending.is_set():
                try:
                    await asyncio.wait_for(self._sending.wait(), UPDATE_SECONDS)
                except TimeoutError:
                    self._update_consumption()

            while self._output.state == ON:
                self._update_consumption()
                self._send_state()
                await asyncio.sleep(UPDATE_SECONDS)
        except asyncio.CancelledError:
            pass

    def _running(self) -> bool:
        """Whether the output is on and reachable; a local output always is."""
        return self._output.state == ON and getattr(self._output, "available", True)

    def _update_consumption(self):
        """Update consumption counters based on elapsed time.

        A stretch that ends with the output unavailable is not counted: the
        output is seen at each update, so a change of availability moves the
        count by at most one update interval.
        """
        now = time.monotonic()
        # Not the output's state: by the time OFF is handled it is already
        # off, and the stretch since the last update would be lost.
        if self._last_on is not None:
            elapsed = now - self._last_on if getattr(self._output, "available", True) else 0.0

            if self._sensor_type == "power" and self._power_usage is not None:
                self._energy_consumed_Wh += (self._power_usage * elapsed) / 3600.0
                _LOGGER.debug("Energy updated for %s: %.4f Wh", self._id, self._energy_consumed_Wh)
            elif self._sensor_type == "water" and self._flow_rate is not None:
                self._water_consumed_L += (self._flow_rate * elapsed) / 3600.0
                _LOGGER.debug("Water updated for %s: %.4f L", self._id, self._water_consumed_L)

            self._last_on = now
            if self._state_manager is not None:
                self._state_manager.keep_attribute(STATE_KEY, self._id, self._totals(), within=STORE_SECONDS)

    def _totals(self) -> dict[str, float]:
        """What the state file keeps, under the names the broker gets."""
        if self._sensor_type == "water":
            return {"water": self._water_consumed_L}
        return {"energy": self._energy_consumed_Wh}

    def store_total(self) -> None:
        """Count up to now and hand the total to the state file, for the save made at shutdown."""
        self._update_consumption()
        if self._state_manager is not None:
            self._state_manager.save_attribute(STATE_KEY, self._id, self._totals())

    def _subscribe_restore_state(self):
        """Listen for the total the broker keeps, and let readings out once it is known."""
        if self._message_bus is not None:
            self._restore_task = asyncio.create_task(self._restore())

    async def _restore(self) -> None:
        if not self._publishes and any(self._stored.values()):
            self._allow_sending()
        try:
            await self._message_bus.subscribe_and_listen(
                self._sensor_topic, self._on_message, retain_aware=True, owner=self
            )
        except Exception as e:
            # Registered all the same: the next connection subscribes it.
            _LOGGER.debug("Subscribing %s failed: %s", self._sensor_topic, e)
        # The grace starts once the broker has the subscription, not at
        # boot: connecting can take longer than any fixed timeout.
        await self._message_bus.wait_until_subscribed()
        while True:
            await asyncio.sleep(RESTORE_GRACE_SECONDS)
            if self._heard:
                return
            try:
                # The time alone proves nothing: the total may wait unread, or
                # the connection may be gone.
                await self._message_bus.wait_until_caught_up()
            except Exception as e:
                _LOGGER.debug("The broker was not heard out about %s, waiting on: %s", self._id, e)
                continue
            break
        # Listening goes on: a larger total may still come.
        if not self._sending.is_set():
            _LOGGER.info("No state for %s on the broker, counting from what is stored here", self._id)
            self._allow_sending()

    async def _on_message(self, _topic: str, payload: str, retained: bool = False) -> None:
        """Take the total the broker keeps. Nothing here waits: the messages after this one would too."""
        ours_is_out = self._publishes and self._sending.is_set()
        if self._heard or not payload or (ours_is_out and not retained):
            return
        ahead = False
        try:
            data = json.loads(payload)
            for key, total, attribute in (
                ("energy", self.get_total_energy(), "_energy_consumed_Wh"),
                ("water", self.get_total_water(), "_water_consumed_L"),
            ):
                if not isinstance(data, dict) or key not in data:
                    continue
                # As sent, or the rounding would look like a larger total at every start.
                stored = round(_stored_total(float(data[key])), 3)
                # Not larger than what is out, it may be what this run sent.
                if stored > (total if ours_is_out else round(self._stored[key], 3)):
                    # Added: the output may have been on since the start.
                    setattr(self, attribute, getattr(self, attribute) + stored - self._stored[key])
                    self._stored[key] = stored
                    ahead = True
                _LOGGER.info("Restored %s total for %s: %.4f", key, self._id, getattr(self, attribute))
        except Exception as e:
            _LOGGER.warning("Failed to restore state for %s: %s", self._id, e)
        self._heard = True
        self._letting_go = asyncio.create_task(self._store_and_let_go(ahead))
        if self._sending.is_set():
            if ahead:
                self._send_state()
        else:
            self._allow_sending()

    async def _store_and_let_go(self, ahead: bool) -> None:
        """Stop listening; with publishing off, only once the file holds the total.

        Letting go is then what clears the topic, and nothing puts the total
        back there.
        """
        states = self._state_manager
        try:
            if ahead or not self._publishes:
                if states is not None:
                    states.keep_attribute(STATE_KEY, self._id, self._totals(), within=math.inf)
                saved = states is not None and await states.flush()
                if not saved and not self._publishes:
                    _LOGGER.error("The total of %s could not be saved; the broker keeps its copy", self._id)
                    return
            await self._message_bus.unsubscribe_and_stop_listen(self._sensor_topic, self)
        except Exception as e:
            _LOGGER.error("The total of %s could not be stored or let go: %s", self._id, e)

    async def close(self) -> None:
        """Stop listening for the broker's total: the sensor is gone. One being stored is let go when it is."""
        if self._restore_task is not None:
            self._restore_task.cancel()
        if self._message_bus is not None and not self._heard:
            self._heard = True
            await self._message_bus.unsubscribe_and_stop_listen(self._sensor_topic, self)

    def _allow_sending(self) -> None:
        """Let readings out, starting with one if one was wanted; with publishing off, always.

        No retained copy tells a client of an output that stays off then.
        """
        self._sending.set()
        if self._send_once_allowed or not self._publishes:
            self._send_once_allowed = False
            self._send_state()

    def get_current_power(self) -> float:
        """Get current power usage in W (0 if output is OFF or unavailable)."""
        if self._sensor_type != "power":
            return 0.0
        return (self._power_usage or 0.0) if self._running() else 0.0

    def get_total_energy(self) -> float:
        """Get total energy consumed in Wh."""
        return round(self._energy_consumed_Wh, 3)

    def get_current_flow_rate(self) -> float:
        """Get current flow rate in L/h (0 if output is OFF or unavailable)."""
        if self._sensor_type != "water":
            return 0.0
        return (self._flow_rate or 0.0) if self._running() else 0.0

    def get_total_water(self) -> float:
        """Get total water consumed in L."""
        return round(self._water_consumed_L, 3)

    def _send_state(self):
        """Send current state to MQTT and EventBus (for WebSocket/frontend).

        Before the stored total is known, it would take that total's place on
        the broker: sent once it is.
        """
        if not self._sending.is_set():
            self._send_once_allowed = True
            return
        payload = {}
        timestamp = int(time.time())

        if self._sensor_type == "power":
            payload["power"] = self.get_current_power()
            payload["energy"] = self.get_total_energy()

            # Send SensorEvents to frontend via EventBus
            self._event_bus.trigger_event(
                SensorEvent(
                    entity_id=f"{self._id}_power",
                    state=SensorState(
                        id=f"{self._id}_power",
                        name=f"{self._name} Power",
                        state=self.get_current_power(),
                        unit="W",
                        timestamp=timestamp,
                    ),
                )
            )
            self._event_bus.trigger_event(
                SensorEvent(
                    entity_id=f"{self._id}_energy",
                    state=SensorState(
                        id=f"{self._id}_energy",
                        name=f"{self._name} Energy",
                        state=self.get_total_energy(),
                        unit="Wh",
                        timestamp=timestamp,
                    ),
                )
            )
        elif self._sensor_type == "water":
            payload["volume_flow_rate"] = self.get_current_flow_rate()
            payload["water"] = self.get_total_water()

            # Send SensorEvents to frontend via EventBus
            self._event_bus.trigger_event(
                SensorEvent(
                    entity_id=f"{self._id}_flow",
                    state=SensorState(
                        id=f"{self._id}_flow",
                        name=f"{self._name} Flow Rate",
                        state=self.get_current_flow_rate(),
                        unit="L/h",
                        timestamp=timestamp,
                    ),
                )
            )
            self._event_bus.trigger_event(
                SensorEvent(
                    entity_id=f"{self._id}_water",
                    state=SensorState(
                        id=f"{self._id}_water",
                        name=f"{self._name} Water",
                        state=self.get_total_water(),
                        unit="L",
                        timestamp=timestamp,
                    ),
                )
            )

        self._message_bus.send_message(
            topic=self._sensor_topic,
            payload=payload,
            retain=True,
        )
        _LOGGER.debug("Sent state for %s: %s", self._id, payload)
