"""Internal snapshots and events for GPIO, CAN and the control loop.

These objects are built by device drivers. External configuration and the
public API keep their validated models. WebSocket subscribers get validated
copies only when a client is connected.
"""

import time
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal, get_args

from boneio.const import ClickTypes
from boneio.core.cause import current

_CLICKS = frozenset(get_args(ClickTypes))


def _check_text(state: Any, required: tuple[str, ...], optional: tuple[str, ...] = ()) -> None:
    """Fail where the state is built, not later at whoever reads it."""
    for name in required + optional:
        value = getattr(state, name)
        if not isinstance(value, str) and not (value is None and name in optional):
            raise TypeError(f"{type(state).__name__}.{name} must be text, got {value!r}")


def _whole(name: str, value: Any) -> int:
    """A whole number, also when it was computed as 54.0."""
    number = int(value)
    if number != float(value):
        raise ValueError(f"{name} must be a whole number, got {value!r}")
    return number


@dataclass(slots=True, kw_only=True)
class InputState:
    """Input state model."""
    name: str
    state: str
    type: str
    pin: str
    timestamp: float
    boneio_input: str
    area: str | None = None
    remote: bool = False

    def __post_init__(self) -> None:
        _check_text(self, ("name", "state", "type", "pin", "boneio_input"), ("area",))
        self.timestamp = float(self.timestamp)


@dataclass(slots=True, kw_only=True)
class OutputState:
    """Output state model."""
    id: str
    name: str
    state: str
    type: str
    expander_id: str | None
    pin: str | None
    timestamp: float | None = None
    area: str | None = None
    interlock_groups: list[str] = field(default_factory=list)
    # Adjustable duration fields (optional, only present when feature is enabled)
    adjustable_duration: bool = False
    adjustable_duration_value: float | None = None
    duration_min: float | None = None
    duration_max: float | None = None
    duration_unit: str | None = None
    # Remote output flag
    remote: bool = False
    # "<device_id>/<output_id>" of the device entity a remote output drives
    remote_target: str | None = None
    # Brightness (0-255) for dimmable lights
    brightness: int | None = None

    def __post_init__(self) -> None:
        _check_text(self, ("id", "name", "state", "type"), ("expander_id", "pin", "area", "remote_target"))
        self.interlock_groups = list(self.interlock_groups)
        if self.brightness is not None:
            self.brightness = _whole("brightness", self.brightness)


@dataclass(slots=True, kw_only=True)
class CoverState:
    """Cover state model."""
    id: str
    name: str
    state: str
    position: int
    current_operation: str
    timestamp: float | None = None
    tilt: int = 0  # Tilt position (0-100)
    kind: str
    area: str | None = None
    # "<device_id>/<cover_id>" of the device entity a remote cover drives
    remote_target: str | None = None
    # ids of the member covers when this entity is a cover group
    members: list[str] | None = None
    # False while a remote cover's device, or every member of a group, is out of reach
    available: bool | None = None
    # False for a remote cover that only opens, closes and stops; None when not told
    supports_position: bool | None = None

    def __post_init__(self) -> None:
        _check_text(self, ("id", "name", "state", "current_operation", "kind"), ("area", "remote_target"))
        self.position = _whole("position", self.position)
        self.tilt = _whole("tilt", self.tilt)
        if self.members is not None:
            self.members = list(self.members)


@dataclass(slots=True, kw_only=True)
class GroupState:
    """Output group state model."""
    id: str
    name: str
    state: str
    type: str
    timestamp: float | None = None
    area: str | None = None

    def __post_init__(self) -> None:
        _check_text(self, ("id", "name", "state", "type"), ("area",))


@dataclass(slots=True, kw_only=True)
class SensorState:
    """Sensor state model."""
    id: str
    name: str
    state: float | str | None
    unit: str | None
    timestamp: float | None
    attributes: dict[str, float | str | int | bool | None] | None = None

    def __post_init__(self) -> None:
        _check_text(self, ("id", "name"), ("unit",))
        if self.state is not None and not isinstance(self.state, str):
            self.state = float(self.state)
        if self.attributes is not None:
            self.attributes = dict(self.attributes)


@dataclass(slots=True, kw_only=True)
class HostSensorState:
    """Host sensor state model."""
    id: str
    name: str
    state: str
    timestamp: float | None = None

    def __post_init__(self) -> None:
        _check_text(self, ("id", "name", "state"))


@dataclass(slots=True, kw_only=True)
class InputEvent:
    """A press or a state of an input, for its actions and for who listens.

    ``press`` is set by a source that numbers its presses: reports of one hold
    have the same number, and 0 says the neighbour gave none. ``began`` is
    the loop time a press detected here began. ``made`` is when the event was,
    monotonic. ``hold_lost``, with no click, says that a release can no longer
    be heard. ``late``, with no click either, is a press or a change told too
    late to act on: whoever takes presses takes none, and only what follows
    the input's state hears of it (``InputManager``).
    """

    event_type: ClassVar[Literal["input"]] = "input"
    entity_id: str
    click_type: ClickTypes | None = None
    duration: float | None = None
    state: InputState
    publish_only: bool = False
    press: int | None = None
    began: float | None = None
    made: float = field(default_factory=time.monotonic)
    hold_lost: bool = False
    late: ClickTypes | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.entity_id, str) or not isinstance(self.state, InputState):
            raise TypeError("Invalid input event")
        for click in (self.click_type, self.late):
            if click is not None and click not in _CLICKS:
                raise ValueError(f"Invalid click type {click!r}")
        if not isinstance(self.publish_only, bool):
            raise TypeError("publish_only must be a boolean")
        if self.duration is not None:
            self.duration = float(self.duration)


@dataclass(slots=True, kw_only=True)
class OutputEvent:
    event_type: ClassVar[Literal["output"]] = "output"
    entity_id: str
    state: OutputState
    cause: dict[str, Any] | None = field(default_factory=current, repr=False)


@dataclass(slots=True, kw_only=True)
class CoverEvent:
    event_type: ClassVar[Literal["cover"]] = "cover"
    entity_id: str
    state: CoverState
    cause: dict[str, Any] | None = field(default_factory=current, repr=False)


@dataclass(slots=True, kw_only=True)
class GroupEvent:
    event_type: ClassVar[Literal["group"]] = "group"
    entity_id: str
    state: GroupState
    cause: dict[str, Any] | None = field(default_factory=current, repr=False)


@dataclass(slots=True, kw_only=True)
class SensorEvent:
    event_type: ClassVar[Literal["sensor"]] = "sensor"
    entity_id: str
    state: SensorState


@dataclass(slots=True, kw_only=True)
class HostEvent:
    event_type: ClassVar[Literal["host"]] = "host"
    entity_id: str
    state: HostSensorState


ControlEvent = InputEvent | OutputEvent | CoverEvent | GroupEvent | SensorEvent | HostEvent
