"""Virtual switches: build them, restore them, announce them.

Small by design. A virtual switch has no hardware to probe, no bus to share
and nothing that can fail at runtime, so this manager only has to get three
things right: the state it comes up in, the Home Assistant announcement, and
finding one by id when a condition or an action asks for it.

Commands arrive through ``Manager.receive_message`` — the controller already
subscribes to the whole ``cmd/+/+/#`` tree, so there is nothing to subscribe
to here.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING

from boneio.components.virtual_switch import VirtualSwitch
from boneio.const import VIRTUAL_SWITCH
from boneio.core.messaging.dispatch import PRIVATE_META_KEY
from boneio.core.utils.naming import resolve_id
from boneio.exceptions import EntriesFailed, FailedAtStart, Reason, StartErrors, goes_on, reason_of

if TYPE_CHECKING:
    from boneio.core.manager import Manager

_LOGGER = logging.getLogger(__name__)


def delay_key(switch_id: str) -> str:
    """The key a switch's delayed actions are tracked under, apart from inputs'."""
    return f"{VIRTUAL_SWITCH}:{switch_id}"


class VirtualSwitchManager:
    """Owns every configured virtual switch.

    Args:
        manager: The manager, for the message bus, the event bus and state.
        config: The parsed ``virtual_switch:`` section.
    """

    def __init__(self, manager: Manager, config: list[dict] | None = None) -> None:
        self._manager = manager
        self._switches: dict[str, VirtualSwitch] = {}
        self._entries: dict[str, dict] = {}
        #: Why switches did not come up with the controller.
        self.failed_at_start: FailedAtStart = {(VIRTUAL_SWITCH, VIRTUAL_SWITCH): StartErrors()}
        if config:
            self.configure(config)

    def configure(self, config: list[dict], errors: list[str] | None = None) -> None:
        """Build the switches, restoring the state of the ones that ask for it.

        One left out is added to ``errors``, and so is one whose actions
        cannot be read; at a start, without ``errors``, the latter is raised.

        The manager calls this after binding the object to
        ``manager.virtual_switches``: an action that targets another switch is
        resolved through that attribute, so it has to exist by then.
        """
        errors = self.failed_at_start[VIRTUAL_SWITCH, VIRTUAL_SWITCH] if errors is None else errors
        for entry in config:
            # An explicit id wins; otherwise it is made from the name, so that
            # `name: Nie ma nas w domu` is enough and the config says the same
            # words the panel does.
            switch_id = resolve_id(entry)
            if not switch_id:
                _LOGGER.error(
                    "Virtual switch with no name to make an id from, skipping: %s", entry
                )
                errors.append(Reason("virtual switch '': no id or name"))
                continue
            if switch_id in self._switches:
                _LOGGER.error("Duplicate virtual switch id '%s', skipping.", switch_id)
                errors.append(Reason(f"virtual switch '{switch_id}': another one has this id"))
                continue

            restore = entry.get("restore_state", True)
            initial = bool(entry.get("initial", False))
            restored = (
                bool(
                    self._manager._state_manager.get(
                        attr_type=VIRTUAL_SWITCH, attr=switch_id, default_value=initial
                    )
                )
                if restore
                else initial
            )

            switch = VirtualSwitch(
                id=switch_id,
                name=entry.get("name") or switch_id,
                icon=entry.get("icon"),
                area=entry.get("area"),
                show_in_ha=entry.get("show_in_ha", True),
                restored_state=restored,
                event_bus=self._manager._event_bus,
                message_bus=self._manager._message_bus,
                topic_prefix=self._manager._topic_prefix,
                state_save=self._make_saver(switch_id) if restore else None,
                action_runner=lambda actions, key=delay_key(switch_id): (
                    self._manager.execute_actions(actions, input_id=key)
                ),
                cancel_pending=lambda key=delay_key(switch_id): (
                    self._manager.cancel_delayed_actions(key)
                ),
            )
            self._switches[switch_id] = switch
            self._entries[switch_id] = entry

        # Second pass: an action may target another virtual switch, and
        # resolving that needs every switch to exist first.
        for entry in config:
            switch = self._switches.get(resolve_id(entry))
            raw = entry.get("actions") or {}
            if switch is None or not raw:
                continue
            try:
                switch.set_actions(self._manager.parse_actions(pin=switch.id, actions=raw))
            except Exception as err:
                if not goes_on(err, errors):
                    raise
                _LOGGER.exception("Could not set the actions of virtual switch '%s'", switch.id)
                errors.append(reason_of(err, f"virtual switch '{switch.id}': its actions"))

        if self._switches:
            _LOGGER.info(
                "Configured %d virtual switch(es): %s",
                len(self._switches),
                list(self._switches),
            )

    def _make_saver(self, switch_id: str):
        """Return a callback that persists one switch's state.

        Stores the boolean rather than the "ON"/"OFF" string: the state file is
        read back by :meth:`_configure` as a boolean, and a type that survives
        a round trip through JSON without a parse step is one less thing to get
        wrong on a device that loses power mid-write.
        """

        def save(state: str) -> None:
            self._manager._state_manager.save_attribute(
                attr_type=VIRTUAL_SWITCH, attribute=switch_id, value=state == "ON"
            )

        return save

    # ── lookups ──────────────────────────────────────────────────────────

    def get(self, switch_id: str) -> VirtualSwitch | None:
        """Find a switch by id, or None."""
        return self._switches.get(switch_id)

    def all(self) -> list[VirtualSwitch]:
        """Every configured switch."""
        return list(self._switches.values())

    # ── announcements ────────────────────────────────────────────────────

    def publish_discovery(self) -> None:
        """Announce every switch to Home Assistant, a hidden one to the native API only."""
        from boneio.integration.homeassistant import ha_switch_availabilty_message

        native_api = self._manager._config_helper.native_api_enabled is True
        for switch in self._switches.values():
            if not switch.show_in_ha and not native_api:
                continue
            payload = ha_switch_availabilty_message(
                id=switch.id,
                name=switch.name,
                config_helper=self._manager._config_helper,
                device_type=VIRTUAL_SWITCH,
                area=switch.area,
            )
            if switch.icon:
                payload["icon"] = switch.icon
            announce = self._manager.publish_ha_discovery if switch.show_in_ha else self._manager.announce_hidden
            announce(id=switch.id, ha_type="switch", payload=payload)

    def _remove_discovery(self, switch: VirtualSwitch) -> None:
        """Take back the announcement of a switch that is gone, or is hidden now, from whoever it was made to."""
        helper = self._manager._config_helper
        if switch.show_in_ha:
            topic = f"{helper.ha_discovery_prefix}/switch/{helper.serial_number}/{switch.id}/config"
            # An output of the same id announces on the same topic, and may hold it now.
            if any(
                msg["topic"] == topic and msg["payload"].get(PRIVATE_META_KEY, {}).get("source") == VIRTUAL_SWITCH
                for msg in helper.autodiscovery_msgs
            ):
                self._manager.send_message(topic=topic, payload=None, retain=True)
                helper.remove_autodiscovery_msg("switch", topic)
            elif helper.native_api_enabled is True:
                self._manager.withdraw_from_native_api(
                    f"{helper.topic_prefix.replace('/', '_')}_{VIRTUAL_SWITCH}{switch.id}"
                )
        elif helper.native_api_enabled is True:
            self._manager.announce_hidden(switch.id, "switch", None)

    async def arm_returns(self, switch_ids) -> None:
        """Schedule again each switch's delayed step back to the other state.

        A switch restored ON after a restart, or rebuilt by a reload, would
        otherwise stay in a state its actions meant to leave after a while:
        nothing ran the actions of that state in this process. The delay
        counts again in full, from now.
        """
        for switch_id in switch_ids:
            switch = self._switches.get(switch_id)
            if switch is None:
                continue
            back = [
                action for action in switch.actions_of_current_state()
                if action.get("action") == VIRTUAL_SWITCH
                and action.get("boneio_virtual_switch") == switch_id
                and action.get("delay")
            ]
            if back:
                _LOGGER.info("Virtual switch '%s' is %s: its delayed return is set again",
                             switch_id, "ON" if switch.is_active else "OFF")
                await self._manager.execute_actions(back, input_id=delay_key(switch_id))

    async def republish_states(self) -> None:
        """Re-publish every state.

        Retained messages usually make this unnecessary. Usually: a broker that
        was reinstalled, or one configured without persistence, comes back with
        an empty retained set, and a mode nobody can see is a mode nobody
        trusts.
        """
        for switch in self._switches.values():
            await switch.async_send_state()

    # ── reload ───────────────────────────────────────────────────────────

    async def reload(self, config: list[dict] | None, unread: Iterable[str] = ()) -> None:
        """Adopt a new section.

        Switches that survive keep their state — reloading the configuration
        should not silently turn off a mode the house is running on. Only ones
        that were removed lose it, which is what removing them means.

        The state is handed over with ``async_adopt_state`` rather than a turn
        on: a reload is not somebody flipping the switch, and running the
        actions here would fire every configured scene each time anyone saved
        an unrelated edit on this page.

        Args:
            config: The section.
            unread: Switches it leaves out that are not deleted: each goes on as it was.

        Raises:
            RuntimeError: Some switches were left out. Raised at the end: the
                others are there.
        """
        errors: list[str] = []
        previous = self._switches
        previous_entries = self._entries
        kept_ids = [switch_id for switch_id in previous if switch_id in unread]
        self._switches = {switch_id: previous[switch_id] for switch_id in kept_ids}
        self._entries = {switch_id: previous_entries[switch_id] for switch_id in kept_ids}
        self.configure(config or [], errors)

        # Delayed actions of a switch that is gone, or whose entry changed,
        # belong to a config that no longer exists.
        for switch_id, entry in previous_entries.items():
            if self._entries.get(switch_id) != entry:
                self._manager.cancel_delayed_actions(delay_key(switch_id))

        for switch_id, switch in self._switches.items():
            kept = previous.get(switch_id)
            if kept is not None and kept.is_active != switch.is_active:
                await switch.async_adopt_state(kept.is_active)

        # A changed switch lost its pending step above; one that turns it back
        # later (an auto-off) is set again, from now.
        await self.arm_returns(
            switch_id for switch_id, entry in previous_entries.items()
            if switch_id in self._entries and self._entries[switch_id] != entry
        )

        for switch_id, old in previous.items():
            switch = self._switches.get(switch_id)
            if switch is None or (old.show_in_ha and not switch.show_in_ha):
                self._remove_discovery(old)
        self.publish_discovery()
        await self.republish_states()
        if errors:
            raise EntriesFailed(errors)
