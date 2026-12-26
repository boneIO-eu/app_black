"""The ``virtual_switch`` section: flags that conditions read and actions set.

Its actions are the
inputs' actions, checked by the same models.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import AfterValidator, Field, model_validator

from boneio.core.config.models.base import Model, Str, refusal, section, unique_resolved_ids
from boneio.core.config.models.inputs import UNION_TAGS, Action  # noqa: F401 - UNION_TAGS for error paths
from boneio.core.utils.naming import resolve_id


class SwitchActions(Model):
    on_turn_on: list[Action] | None = None
    on_turn_off: list[Action] | None = None


class VirtualSwitch(Model):
    # A null reads as "None", as config.yaml always has; see Model.nullable.
    nullable = frozenset({"id"})

    name: str = Field(description="Name")
    description: str | None = Field(None, description="What this flag is for.")
    id: Str = Field(None, description="Identifier, if the one made from the name will not do.")
    area: str | None = Field(None, description="Area/room for Home Assistant grouping.")
    icon: str | None = Field(None, description="Home Assistant icon, e.g. `mdi:weather-night`.")
    restore_state: bool = Field(True, description="Remember the state across a restart.")
    initial: bool = Field(False, description="State to start in when there is nothing to restore.")
    show_in_ha: bool = Field(True, description="Announce this switch to Home Assistant.")
    actions: SwitchActions | None = Field(None, description="Actions to run when this switch changes.")

    @model_validator(mode="after")
    def _does_not_set_itself(self) -> VirtualSwitch:
        # The runtime guard stops the recursion by refusing to act, so such a
        # switch would load, look right, and do half of what it says. A delayed
        # step back to the other state runs after the change's own actions have
        # finished, so "on, then off after 2h" works; a toggle would flip for ever.
        switch_id = resolve_id({"id": self.id, "name": self.name})
        if not switch_id or self.actions is None:
            return self
        for key, back in (("on_turn_on", "OFF"), ("on_turn_off", "ON")):
            for action in getattr(self.actions, key) or []:
                if action.action != "virtual_switch" or action.boneio_virtual_switch != switch_id:
                    continue
                if action.action_output == back and action.delay and action.delay.total_in_seconds > 0:
                    continue
                raise ValueError(
                    f"Virtual switch '{switch_id}' sets itself in '{key}', which cannot "
                    "work: the change that would run the actions is the one they are "
                    f"trying to make. Only a delayed {back} is allowed there."
                )
        return self


def _no_delayed_loop(switches: list[VirtualSwitch]) -> list[VirtualSwitch]:
    """Refuse switches that would set each other back and forth for ever.

    A change of a switch to a state runs actions that set switches to states;
    those are the edges of a graph of (switch, state). A loop in it with a
    delayed step never ends: each step runs after the previous change has
    finished, where the guard against a switch setting itself mid-change no
    longer sees it. A loop with no delay is stopped by that guard.
    """
    edges: dict[tuple[str, str], list[tuple[tuple[str, str], list | None]]] = {}  # with a delay, where the action is
    for i, switch in enumerate(switches):
        switch_id = resolve_id({"id": switch.id, "name": switch.name})
        if not switch_id or switch.actions is None:
            continue
        for key, state in (("on_turn_on", "ON"), ("on_turn_off", "OFF")):
            for j, action in enumerate(getattr(switch.actions, key) or []):
                if action.action != "virtual_switch" or not action.boneio_virtual_switch:
                    continue
                delayed = [i, "actions", key, j] if action.delay and action.delay.total_in_seconds > 0 else None
                targets = ("ON", "OFF") if action.action_output == "TOGGLE" else (action.action_output,)
                for target in targets:
                    edges.setdefault((switch_id, state), []).append(((action.boneio_virtual_switch, target), delayed))

    def reaches(start: tuple[str, str], goal: tuple[str, str]) -> bool:
        seen, todo = set(), [start]
        while todo:
            node = todo.pop()
            if node == goal:
                return True
            if node not in seen:
                seen.add(node)
                todo.extend(target for target, _ in edges.get(node, []))
        return False

    for source, targets in edges.items():
        for target, delayed in targets:
            if delayed and reaches(target, source):
                raise refusal(
                    "flags_set_each_other",
                    f"virtual switch '{source[0]}' turned {source[1]} sets '{target[0]}' {target[1]} "
                    f"after a delay, which leads back to '{source[0]}' {source[1]}: the switches "
                    "would set each other for ever",
                    path=delayed,
                )
    return switches


SECTION_ADAPTERS = {
    "virtual_switch": section(
        Annotated[list[VirtualSwitch], AfterValidator(unique_resolved_ids), AfterValidator(_no_delayed_loop)],
        "Virtual switches — an on/off flag with no relay behind it.",
    ),
}
