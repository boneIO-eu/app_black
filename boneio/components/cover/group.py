"""Cover group: several covers (local and remote) driven as one."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from boneio.const import CLOSED, CLOSING, COVER, IDLE, OPEN, OPENING, UNKNOWN
from boneio.core.events import EventBus
from boneio.core.messaging import BasicMqtt
from boneio.models.control import CoverEvent, CoverState

_LOGGER = logging.getLogger(__name__)


class CoverGroup(BasicMqtt):
    """Shared state of member covers and fan-out of commands to them.

    Position and tilt are the rounded mean over available members, the group is
    open when any member is, and it moves in the direction most members move
    (a tie counts as opening). A member whose position is not known (``is_open``
    None) gets the commands and does not count for its position. Members that
    cannot be resolved yet are skipped and counted from the next ``recompute``
    on. Tilt commands are refused unless every resolved member is venetian or
    reports tilt support.
    """

    is_group = True

    def __init__(
        self,
        id: str,
        name: str | None,
        members: list[str],
        event_bus: EventBus,
        resolve: Callable[[str], Any | None],
        run_command: Callable[[Any, str, dict, bool | None], Awaitable[Any]],
        area: str | None = None,
        device_class: str | None = None,
        show_in_ha: bool = True,
        on_tilt_change: Callable[[], None] | None = None,
        **kwargs,
    ) -> None:
        BasicMqtt.__init__(self, id=id, name=name or id, topic_type=COVER, **kwargs)
        self._members = list(members)
        self._event_bus = event_bus
        self._resolve = resolve
        self._run_command = run_command
        self.area = area
        self.device_class = device_class
        self.show_in_ha = show_in_ha
        # Whether it was last announced with only this controller's covers in it; None before that.
        self.announced_own: bool | None = None
        self._on_tilt_change = on_tilt_change
        self._last_operation = CLOSING
        self._last_sent: tuple | None = None
        self._had_tilt = self.has_tilt
        for member_id in self._members:
            event_bus.add_event_listener(
                event_type="cover", entity_id=member_id, listener_id=self.id, target=self._on_member_event
            )

    @property
    def members(self) -> list[str]:
        return list(self._members)

    def _resolved(self) -> list[Any]:
        return [m for m in map(self._resolve, self._members) if m is not None]

    def _available(self) -> list[Any]:
        return [m for m in self._resolved() if getattr(m, "available", True)]

    def _shown(self) -> list[Any]:
        """Members to take position from: the reachable ones, or with none, where all were last seen.

        Those whose position is known, unless none is.
        """
        members = self._available() or self._resolved()
        return [m for m in members if m.is_open is not None] or members

    @property
    def has_tilt(self) -> bool:
        resolved = self._resolved()
        return bool(resolved) and all(self._tilts(m) for m in resolved)

    @staticmethod
    def _tilts(member: Any) -> bool:
        return member.kind == "venetian" or getattr(member, "supports_tilt", False) is True

    @property
    def kind(self) -> str:
        return "venetian" if self.has_tilt else "time"

    @staticmethod
    def _mean(values: list[float]) -> int:
        # half up: round() would take 16.5 to 16
        return int(sum(values) / len(values) + 0.5) if values else 0

    @property
    def position(self) -> int:
        return self._mean([m.position for m in self._shown()])

    @property
    def tilt_position(self) -> int:
        return self._mean([getattr(m, "tilt_position", None) or getattr(m, "tilt", 0) for m in self._shown()])

    @property
    def available(self) -> bool:
        return bool(self._available())

    @property
    def is_open(self) -> bool | None:
        """Whether any member is open; None while no member's position is known."""
        members = [m.is_open for m in self._shown()]
        return None if members and None in members else any(members)

    @property
    def current_operation(self) -> str:
        ops = [m.current_operation for m in self._available()]
        opening, closing = ops.count(OPENING), ops.count(CLOSING)
        if not opening and not closing:
            return IDLE
        return OPENING if opening >= closing else CLOSING

    @property
    def state(self) -> str:
        operation = self.current_operation
        if operation != IDLE:
            return operation
        if self.is_open is None:
            return UNKNOWN
        return OPEN if self.is_open else CLOSED

    @property
    def json_position(self) -> dict[str, int]:
        if self.has_tilt:
            return {"position": self.position, "tilt": self.tilt_position}
        return {"position": self.position}

    # -- state --------------------------------------------------------------

    async def _on_member_event(self, event: Any = None) -> None:
        self.recompute()

    def recompute(self) -> None:
        """Recalculate the group and send its state when something changed."""
        has_tilt = self.has_tilt
        if has_tilt != self._had_tilt:
            self._had_tilt = has_tilt
            if self._on_tilt_change:
                self._on_tilt_change()
        operation = self.current_operation
        if operation != IDLE:
            self._last_operation = operation
        signature = (
            self.state, self.is_open, self.json_position["position"], self.tilt_position, operation, self.available, has_tilt
        )
        if signature == self._last_sent:
            return
        self._last_sent = signature
        self.send_state(self.state, self.json_position)

    def cover_state(self) -> CoverState:
        """The group's state as the panel and the event bus see it."""
        return CoverState(
            id=self.id,
            name=self.name,
            state=self.state,
            kind=self.kind,
            timestamp=time.time(),
            current_operation=self.current_operation,
            area=self.area,
            members=self.members,
            available=self.available,
            **self.json_position,
        )

    def send_state(self, state: str, json_position: dict[str, int]) -> None:
        """Publish whether the group is available and, while it is, its state as far as it is known.

        With no member to read, position and state are placeholders, and a
        retained one would show a closed group that nobody has seen closed.
        Home Assistant shows the group unavailable instead of its last state,
        which could be a movement that a slave going offline cut short.
        """
        available = self.available
        # The panel greys the tile out; MQTT keeps the last state, shown unavailable.
        self._event_bus.trigger_event(CoverEvent(entity_id=self.id, state=self.cover_state()))
        self._message_bus.send_message(
            topic=f"{self._send_topic}/availability", payload="online" if available else "offline", retain=True
        )
        if not available:
            return
        # Home Assistant takes "None" for unknown; it also ends a movement shown there.
        payload = "None" if state == UNKNOWN else state
        self._message_bus.send_message(topic=f"{self._send_topic}/state", payload=payload, retain=True)
        if self.is_open is None:
            return
        self._message_bus.send_message(topic=f"{self._send_topic}/pos", payload=json.dumps(json_position), retain=True)

    # -- commands -----------------------------------------------------------

    def _resolve_toggle(self, action: str, data: dict) -> str:
        """Turn a toggle action into OPEN, CLOSE or STOP from the group's own state."""
        if self.current_operation != IDLE:
            return "STOP"
        position = self.position
        if action == "TOGGLE":
            return "OPEN" if position == 0 else "CLOSE"
        if action == "TOGGLE_OPEN":
            return "OPEN"
        if action == "TOGGLE_CLOSE":
            return "CLOSE"
        # SMART_TOGGLE
        if position <= data.get("always_open_till", 50):
            return "OPEN"
        if position >= 100:
            return "CLOSE"
        return "OPEN" if self._last_operation == CLOSING else "CLOSE"

    async def run(self, action_cover: str, extra_data: dict | None = None, restore_tilt: bool | None = None) -> bool:
        """Send one ``cover_actions`` command to every available member; STOP to the others too.

        Toggle actions are resolved once, on the group's state, so all members get the same command.

        Returns:
            False when no member took it.
        """
        action = action_cover.upper()
        data = extra_data or {}
        if action in ("TOGGLE", "TOGGLE_OPEN", "TOGGLE_CLOSE", "SMART_TOGGLE"):
            action = self._resolve_toggle(action, data)
            data = {}
        if action.startswith("TILT") and not self.has_tilt:
            _LOGGER.warning("Cover group %s has members without tilt, ignoring %s", self.id, action)
            return False
        # A member taken for unreachable may be moving all the same.
        members = self._resolved() if action == "STOP" else self._available()
        results = await asyncio.gather(
            *(self._run_command(m, action, data, restore_tilt) for m in members), return_exceptions=True
        )
        for member, result in zip(members, results):
            if isinstance(result, BaseException):
                _LOGGER.error(
                    "Cover group %s: %s failed on %s: %r", self.id, action, getattr(member, "id", member), result
                )
        return any(result is not False and not isinstance(result, BaseException) for result in results)

    async def open(self) -> bool:
        return await self.run("OPEN")

    async def close(self) -> bool:
        return await self.run("CLOSE")

    async def stop(self) -> bool:
        return await self.run("STOP")

    async def toggle(self) -> bool:
        return await self.run("TOGGLE")

    async def toggle_open(self) -> None:
        await self.run("TOGGLE_OPEN")

    async def toggle_close(self) -> None:
        await self.run("TOGGLE_CLOSE")

    async def smart_toggle(self, always_open_till: int = 50) -> None:
        await self.run("SMART_TOGGLE", {"always_open_till": always_open_till})

    async def set_cover_position(self, position: int) -> bool:
        return await self.run("SET_POSITION", {"position": position})

    async def set_tilt(self, tilt_position: int) -> bool:
        return await self.run("TILT", {"tilt_position": tilt_position})

    async def tilt_open(self) -> None:
        await self.run("TILT_OPEN")

    async def tilt_close(self) -> None:
        await self.run("TILT_CLOSE")

    async def tilt_step_open(self, tilt_step: int | None = None) -> None:
        await self.run("TILT_STEP_OPEN", {} if tilt_step is None else {"tilt_step": tilt_step})

    async def tilt_step_close(self, tilt_step: int | None = None) -> None:
        await self.run("TILT_STEP_CLOSE", {} if tilt_step is None else {"tilt_step": tilt_step})
