"""The ``threshold`` section: a numeric sensor read as a binary sensor.

A threshold is on while its sensor's value is above ``above``, below
``below``, or between the two when both are set; it turns off only once the
value is ``hysteresis`` past the bound. Its actions are a binary sensor's,
checked by the same models.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import AfterValidator, Field, model_validator

from boneio.core.config.models.base import Model, Str, section, unique_resolved_ids
from boneio.core.config.models.inputs import UNION_TAGS, BinarySensorActions  # noqa: F401 - UNION_TAGS for error paths


class Threshold(Model):
    id: Str = Field(description="Threshold ID")
    name: str | None = Field(None, description="Display Name")
    sensor_id: str = Field(description="Sensor ID (any numeric sensor)")
    above: float | None = Field(None, description="On above this value")
    below: float | None = Field(None, description="On below this value")
    hysteresis: Annotated[float, Field(ge=0)] = Field(0, description="Hysteresis")
    show_in_ha: bool = Field(False, description="Forward to Home Assistant")
    area: str | None = Field(None, description="Area (for HA)")
    device_class: str | None = Field(None, description="Device Class (for HA)")
    actions: BinarySensorActions | None = None

    @model_validator(mode="after")
    def _has_a_bound(self) -> Threshold:
        if self.above is None and self.below is None:
            raise ValueError("set above, below, or both")
        if self.above is not None and self.below is not None and self.below <= self.above:
            raise ValueError("with both bounds the threshold is on between them: below must be greater than above")
        return self


SECTION_ADAPTERS = {
    "threshold": section(
        Annotated[list[Threshold], AfterValidator(unique_resolved_ids)],
        "Thresholds of boneIO Black: any numeric sensor turned into a binary sensor that runs actions "
        "when its value crosses a bound (pressed) and comes back (released).",
    )
}
