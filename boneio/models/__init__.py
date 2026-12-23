"""Public API models, loaded only when requested by name.

Importing the control loop or MQTT messages must work before WebUI starts.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from boneio.models.events import Event, StateUpdate
    from boneio.models.state import (
        CoverResponse,
        CoverState,
        GroupState,
        HostSensorState,
        InputsResponse,
        InputState,
        OutputsResponse,
        OutputState,
        PositionDict,
        SavedPositionDict,
        SensorState,
    )

__all__ = [
    # State models
    "InputState",
    "OutputState",
    "CoverState",
    "SensorState",
    "HostSensorState",
    "GroupState",
    # Response models
    "InputsResponse",
    "OutputsResponse",
    "CoverResponse",
    "StateUpdate",
    # Utility
    "PositionDict",
    "SavedPositionDict",
]


def __getattr__(name: str):
    if name in ("Event", "StateUpdate"):
        from boneio.models import events as source
    elif name in __all__:
        from boneio.models import state as source
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(source, name)
    globals()[name] = value
    return value
