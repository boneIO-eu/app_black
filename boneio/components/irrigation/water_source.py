"""Water source configuration for irrigation controllers."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from boneio.components.output.basic import BasicOutput

_LOGGER = logging.getLogger(__name__)


@dataclass
class WaterSource:
    """Represents a water source with its associated outputs and timing.

    A water source defines which physical outputs (valves, pumps) need to be
    activated to supply water from this particular source.

    When multiple outputs are defined and output_start_delay_s > 0,
    outputs are activated sequentially (in order) with the specified delay
    between each. On deactivation, outputs are turned off in reverse order.

    Example sources:
    - City water: single valve (OUT_06)
    - Rainwater: valve (OUT_07) + pump (OUT_08) with 2s sequential delay

    Attributes:
        id: Unique identifier for this water source.
        name: Human-readable name.
        outputs: List of outputs to activate when this source is selected.
        output_start_delay_s: Seconds to wait between activating each output (sequential ON).
        output_stop_delay_s: Seconds to wait between deactivating each output (sequential OFF, reverse order).
        pump_start_pump_delay_s: Seconds to wait after opening valve before starting pump.
        pump_start_valve_delay_s: Seconds to wait after starting pump before opening zone valve.
        pump_stop_pump_delay_s: Seconds to wait after closing zone valve before stopping pump.
        pump_stop_valve_delay_s: Seconds to wait after stopping pump before closing source valve.
        pump_switch_off_during_valve_open_delay: Turn off pump during valve open delay.
    """

    id: str
    name: str
    outputs: list[BasicOutput] = field(default_factory=list)
    output_start_delay_s: int = 0
    output_stop_delay_s: int = 0
    pump_start_pump_delay_s: int = 0
    pump_start_valve_delay_s: int = 0
    pump_stop_pump_delay_s: int = 0
    pump_stop_valve_delay_s: int = 0
    pump_switch_off_during_valve_open_delay: bool = False

    async def activate(self, timestamp: float, wanted: Callable[[], bool] = lambda: True) -> bool:
        """Turn ON all outputs for this water source.

        When output_start_delay_s > 0, outputs are activated sequentially
        (first to last) with the configured delay between each one.

        If any output is blocked by an interlock, or the source is no longer
        wanted, all already-activated outputs are rolled back (turned off in
        reverse order).

        Args:
            timestamp: Current timestamp for relay control.
            wanted: Asked after each output and each delay.

        Returns:
            True if all outputs were activated, False if any was blocked or
            the source is no longer wanted.
        """
        for i, output in enumerate(self.outputs):
            result = True  # an ON that raises may have gone through
            keep = False
            try:
                result = await output.async_turn_on(timestamp=timestamp)
                if result and wanted() and self.output_start_delay_s > 0 and i < len(self.outputs) - 1:
                    await asyncio.sleep(self.output_start_delay_s)
                keep = bool(result) and wanted()
            finally:
                if not keep:
                    for on in reversed(self.outputs[: i + 1 if result else i]):
                        await self._turn_off(on, timestamp)
            if not keep:
                return False
        return True

    async def deactivate(self, timestamp: float, wanted: Callable[[], bool] = lambda: True) -> None:
        """Turn OFF all outputs for this water source.

        When output_stop_delay_s > 0, outputs are deactivated in reverse
        order (last to first) with the configured delay between each one.
        One that fails does not keep the others on.

        Args:
            timestamp: Current timestamp for relay control.
            wanted: Asked before each output; the rest stays on once it says no.
        """
        reversed_outputs = list(reversed(self.outputs))
        for i, output in enumerate(reversed_outputs):
            if not wanted():
                return
            await self._turn_off(output, timestamp)
            if self.output_stop_delay_s > 0 and i < len(reversed_outputs) - 1:
                await asyncio.sleep(self.output_stop_delay_s)

    async def _turn_off(self, output: BasicOutput, timestamp: float) -> None:
        try:
            await output.async_turn_off(timestamp=timestamp)
        except Exception as err:
            _LOGGER.error("Water source '%s': failed to turn off %s: %s", self.id, output.id, err)

    @property
    def output_ids(self) -> list[str]:
        """Return list of output IDs for display/logging."""
        return [o.id for o in self.outputs]

