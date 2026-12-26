"""Template Manager — orchestrates composite virtual entities.

Parses the ``template:`` config section and delegates to platform-specific
sub-managers (ThermostatManager, AlarmManager, GateCoverManager).
Routes sensor / input events and manages lifecycle (start, stop, reload).
"""
from __future__ import annotations

import asyncio
import copy
import logging
from typing import TYPE_CHECKING, Any

from boneio.const import ON
from boneio.core.config.config_helper import same_section
from boneio.core.config.yaml_util import ids_unread, section_as_started
from boneio.core.manager.templates.alarm import AlarmManager, _hash_plain_codes
from boneio.core.manager.templates.gate_cover import GateCoverManager
from boneio.core.manager.templates.thermostat import ThermostatManager
from boneio.exceptions import EntriesFailed, FailedAtStart, Reason, StartErrors, joined, reason_of

if TYPE_CHECKING:
    from boneio.core.manager.manager import Manager

_LOGGER = logging.getLogger(__name__)

#: What an entry of each platform is called when it is told of.
_KINDS = {"thermostat": "thermostat", "alarm_control_panel": "alarm panel", "gate_cover": "gate cover"}


class TemplateManager:
    """Orchestrates template sub-managers and routes events between them.

    Args:
        manager: Reference to the main Manager.
        template_config: List of template definitions from YAML config.
    """

    def __init__(
        self,
        manager: Manager,
        template_config: list[dict[str, Any]],
    ) -> None:
        self._manager = manager

        self._thermostats = ThermostatManager(manager)
        self._alarms = AlarmManager(manager)
        self._gates = GateCoverManager(manager)
        # What each live entry was built from, by (platform, id): the entry
        # with its codes hashed, which of its outputs were there, and what it
        # works without.
        self._built: dict[tuple[str, str], tuple[dict[str, Any], set[str], list[str]]] = {}
        # Of the configuration, also those that do not come up.
        self._alarms_at_start = {
            entry.get("id") for entry in template_config if entry.get("platform") == "alarm_control_panel"
        }

        #: Why entries, or parts of them, did not come up with the controller.
        self.failed_at_start: FailedAtStart = {
            ("template", "template"): StartErrors(), ("template", "alarm_outputs"): StartErrors(),
        }
        errors = self.failed_at_start["template", "template"]
        managers = {
            "thermostat": self._thermostats, "alarm_control_panel": self._alarms, "gate_cover": self._gates,
        }
        for entry in template_config:
            platform = entry.get("platform", "")
            if platform not in managers:
                _LOGGER.warning("Unknown template platform: %s", platform)
                continue
            of = f"{_KINDS[platform]} '{entry.get('id') or ''}'"
            try:
                self._configure(managers[platform], entry)
                errors += [joined([what], of) for what in self._built[platform, entry["id"]][2]]
            except Exception as err:
                _LOGGER.error(
                    "Failed to configure template '%s' (%s): %s",
                    entry.get("id", "?"), platform, err,
                )
                errors.append(reason_of(err, of))
        self.failed_at_start["template", "alarm_outputs"] += self.alarms_without()

        _LOGGER.info(
            "TemplateManager initialized: %d thermostats, %d alarm panels, %d gate covers",
            len(self._thermostats.items),
            len(self._alarms.items),
            len(self._gates.items),
        )

    # -- Sub-manager accessors -----------------------------------------------

    @property
    def thermostat_manager(self) -> ThermostatManager:
        """Thermostat sub-manager."""
        return self._thermostats

    @property
    def alarm_manager(self) -> AlarmManager:
        """Alarm panel sub-manager."""
        return self._alarms

    @property
    def gate_manager(self) -> GateCoverManager:
        """Gate cover sub-manager."""
        return self._gates

    # -- Event routing -------------------------------------------------------

    def _on_sensor_event(self, event: Any) -> None:
        """Handle SensorEvent from EventBus and route to matching thermostats.

        Args:
            event: SensorEvent with entity_id and state.
        """
        sensor_id = event.entity_id
        try:
            temperature = float(event.state.state)
        except (ValueError, TypeError, AttributeError):
            return

        matched = self._thermostats.sensor_map.get(sensor_id, [])
        if not matched:
            _LOGGER.debug(
                "SensorEvent '%s' (%.1f°C) has no matching thermostat. "
                "Registered sensor_ids: %s",
                sensor_id, temperature,
                list(self._thermostats.sensor_map.keys()),
            )
        for thermostat in matched:
            thermostat.update_sensor_temperature(sensor_id, temperature)

    def on_input_event(self, input_id: str, event_type: str) -> None:
        """Route input event to matching alarm panels and gate covers.

        Called by InputManager when an input fires.

        Args:
            input_id: The input entity ID.
            event_type: Event type (pressed, single, etc.).
        """
        for alarm in self._alarms.input_map.get(input_id, []):
            alarm.on_input_event(input_id, event_type)

        gates = self._gates.input_map.get(input_id, [])
        if gates:
            is_closed = event_type in ("pressed", "single", "double", "long")
            for gate in gates:
                gate.on_sensor_event(input_id, is_closed)

    # -- HA autodiscovery resend ---------------------------------------------

    async def send_ha_autodiscovery(self) -> None:
        """Resend HA autodiscovery for all template entities."""
        self._thermostats.publish_all_discovery()
        self._alarms.publish_all_discovery()
        self._gates.publish_all_discovery()

    # -- Lifecycle -----------------------------------------------------------

    async def start(self) -> None:
        """Start all template entities (subscribe to MQTT, register EventBus).

        One that fails keeps none of the others from starting: an alarm does
        not wait for a thermostat. The failure is raised at the end, so that
        whoever called tries again.
        """
        self._register_sensor_listeners()
        _LOGGER.info(
            "TemplateManager registered %d sensor listeners",
            len(self._thermostats.sensor_map),
        )

        failed: list[Exception] = []
        for manager in (self._thermostats, self._alarms, self._gates):
            for item in manager.items:
                try:
                    await self._start_item(manager, item)
                except Exception as err:
                    _LOGGER.error("Template '%s' did not start: %s", item.id, err)
                    failed.append(err)
        if failed:
            raise failed[0]
        _LOGGER.info("TemplateManager started all entities")

    async def _start_item(self, manager: Any, item: Any) -> None:
        """Start one entity; on a running one it only subscribes and publishes again."""
        if manager is self._gates:
            # Sync sensor state silently before start() publishes state.
            # Done here (not in configure()) because GPIO manager is now running.
            self._gates.sync_initial_state(item)
        await item.start()

    async def turn_off_leftovers(self) -> None:
        """Settle what a restart broke off and what it brought back on; once, as the application starts.

        An alarm that was pending or triggered goes on. Any other siren, gate
        relays and heaters of a thermostat that is off are turned off. A
        thermostat in heat mode decides about its heater itself.
        """
        left = self._alarms.left_without_an_alarm(self._alarms_at_start)
        # Those that go on first, side by side: no siren waits for another's
        # relay, and none that two alarms share is turned off.
        for result in await asyncio.gather(
            *(alarm.go_on() for alarm in list(self._alarms.items)), return_exceptions=True
        ):
            if isinstance(result, Exception):
                _LOGGER.error("An alarm could not go on after the restart", exc_info=result)
        for output in left:
            if output.state == ON and not any(a.sounds(output.id) for a in self._alarms.items):
                _LOGGER.warning("Output %s was turned on by an alarm that is gone, turning it off", output.id)
                await output.async_turn_off()
        for alarm in list(self._alarms.items):
            await alarm.turn_off_leftovers()
        for gate in list(self._gates.items):
            await gate.turn_off_leftovers()
        for thermostat in list(self._thermostats.items):
            await thermostat.turn_off_leftovers()

    async def stop(self) -> None:
        """Stop all template entities and remove EventBus listeners."""
        event_bus = self._manager.event_bus
        for sensor_id in self._thermostats.sensor_map:
            event_bus.remove_event_listener(
                event_type="sensor",
                entity_id=sensor_id,
                listener_id=f"template_mgr_{sensor_id}",
            )

        async def stop(item: Any) -> None:
            try:
                await item.stop()
                if item in self._thermostats.items:
                    await item.release()
            except Exception:
                _LOGGER.exception("Failed to stop template '%s'", item.id)

        # Side by side: no siren sounds on while another waits for the broker.
        await asyncio.gather(*map(stop, (*self._alarms.items, *self._gates.items, *self._thermostats.items)))

    # -- Hot reload ----------------------------------------------------------

    def rebind_outputs(self) -> None:
        """Point thermostats, gates and alarms at the outputs registered now.

        Called after an output reload. Nothing is built anew, so all keep
        their state: no siren silenced, no thermostat mode reset.
        """
        outputs = self._manager.outputs
        for thermostat in self._thermostats.items:
            thermostat.rebind_outputs(
                lambda o: outputs.resolve_current(o, include_groups=True, holder=f"Thermostat '{thermostat.id}'")
            )
        for gate in self._gates.items:
            gate.rebind_outputs(lambda o: outputs.resolve_current(o, holder=f"Gate '{gate.id}'"))
        for alarm in self._alarms.items:
            alarm.rebind_outputs(outputs.get_output)

    def alarms_without(self) -> list[Reason]:
        """Which outputs the alarms work without now, whatever reload took them away."""
        return self._alarms.without_outputs()

    def _configure(self, manager: Any, entry: dict[str, Any]) -> None:
        """Build one entry and keep what it was built from."""
        built_from = self._compared(entry)
        there = self._outputs_there(entry)
        missing = list(manager.configure(entry) or ())
        self._built[entry["platform"], entry["id"]] = built_from, there, missing

    @staticmethod
    def _compared(entry: dict[str, Any]) -> dict[str, Any]:
        """``entry`` as it is compared with another reading of it: codes hashed, without what needs no rebuild."""
        compared = copy.deepcopy(entry)
        compared.pop("allow_frontend_control", None)
        _hash_plain_codes([compared])
        return compared

    def _outputs_there(self, entry: dict[str, Any]) -> set[str]:
        """Which of the outputs ``entry`` names are registered now, but for those of an alarm."""
        named = [entry.get(key) for key in ("output_id", "pulse_output", "open_output", "close_output", "stop_output")]
        outputs = self._manager.outputs
        groups_too = entry["platform"] == "thermostat"
        return {
            name for name in named
            if name and (
                outputs.get_output(name) is not None
                or groups_too and outputs.get_output_group(name) is not None
            )
        }

    def _runs_as(self, manager: Any, entry: dict[str, Any]) -> bool:
        """Whether building ``entry`` again would give what runs under its id now.

        An alarm takes an output that appeared, and does without one that is
        gone, as it runs: built anew it would be silent, and an entry delay
        over (see :meth:`rebind_outputs`).
        """
        built = self._built.get((entry["platform"], entry["id"]))
        if built is None or sum(item.id == entry["id"] for item in manager.items) != 1:
            return False
        return same_section("template", [built[0]], [self._compared(entry)]) and built[1] == self._outputs_there(entry)

    async def _replace(self, platform: str, manager: Any, entity_id: str, entry: dict[str, Any] | None) -> None:
        """Stop and forget every entity of this id, then build ``entry``, if any.

        A start builds two entries of one id both. A thermostat's output is
        turned off, unless the one built in its place goes on heating.
        """
        self._built.pop((platform, entity_id), None)
        removed = []
        try:
            while (item := manager.get(entity_id)) is not None:
                removed.append(item)
                await manager.remove(entity_id)
            if entry is not None:
                self._configure(manager, entry)
        finally:
            if manager is self._thermostats:
                for old in removed:
                    await manager.hand_over(old, manager.get(entity_id))

    async def reload_templates(self) -> None:
        """Reload template configuration from file.

        Handles adding, removing, and updating all template entities
        without requiring a full application restart. An entry is built anew
        only if that gives something else than what runs: its configuration
        changed, or an output it names appeared or is gone, which an alarm
        takes as it runs. Any other keeps its object with state and timers - an
        alarm stays armed or triggered - and is only announced and published
        again. Of an entry that does not read, what runs under its id goes on
        as it was.

        Raises:
            RuntimeError: Some entries, or parts of them, do not work. Raised
                at the end: the others are reloaded.
        """
        _LOGGER.info("Reloading template configuration")

        config = self._manager._config_helper.get_config()
        kinds = {
            "thermostat": (_KINDS["thermostat"], self._thermostats),
            "alarm_control_panel": (_KINDS["alarm_control_panel"], self._alarms),
            "gate_cover": (_KINDS["gate_cover"], self._gates),
        }
        errors: list[str] = []
        # Irrigation is IrrigationManager's, though it stands in this section.
        listed = config.get("template") or []
        written = [e for e in listed if e.get("platform") != "irrigation"]
        live = {item.id for _, manager in kinds.values() for item in manager.items}
        entries = section_as_started({"template": written}, "template", errors, lambda e: e.get("id") in live)
        # An entry of irrigation that does not read may be one of these all the
        # same; IrrigationManager tells of it.
        others = [e for e in listed if e.get("platform") == "irrigation" and e.get("id") in live]
        # Each on its own: an entry of another platform that reads says nothing of one with the same id that does not.
        unread = ids_unread(written, entries) | ids_unread(others, section_as_started({"template": others}, "template", running=bool))

        # Build maps of new entities by ID
        new: dict[str, dict[str, dict[str, Any]]] = {platform: {} for platform in kinds}
        for entry in entries:
            platform = entry["platform"]
            eid = entry.get("id", "")
            if not eid:
                errors.append(Reason(f"{kinds[platform][0]} '': no id"))
            else:
                if eid in new[platform]:
                    errors.append(Reason(f"{kinds[platform][0]} '{eid}': two entries have this id; the last one is used"))
                new[platform][eid] = entry

        # --- Remove deleted ---
        for platform, (_, manager) in kinds.items():
            for eid in {item.id for item in manager.items} - set(new[platform]) - unread:
                await self._replace(platform, manager, eid, None)

        # --- Add new / update existing ---
        kept: list[tuple[str, Any, Any]] = []
        for platform, (kind, manager) in kinds.items():
            for eid, entry in new[platform].items():
                try:
                    keep = self._runs_as(manager, entry)
                    if not keep:
                        await self._replace(platform, manager, eid, entry)
                    errors += [joined([what], f"{kind} '{eid}'") for what in self._built[platform, eid][2]]
                    if keep:
                        item = manager.get(eid)
                        if manager is self._alarms:
                            self._alarms.run_on(item, entry)
                        kept.append((kind, manager, item))
                    else:
                        await self._start_item(manager, manager.get(eid))
                except Exception as err:
                    _LOGGER.error("Failed to configure %s '%s': %s", kind, eid, err)
                    errors.append(reason_of(err, f"{kind} '{eid}'"))
            order = [entry.get("id") for entry in listed]
            manager._items = sorted(manager.items, key=lambda item, order=order: order.index(item.id))

        # --- Announce what was left running ---
        # Only now: a removal takes back every announcement under its id, that
        # of another platform's entity too.
        for kind, manager, item in kept:
            try:
                manager._publish_discovery(item)
                await self._start_item(manager, item)
            except Exception as err:
                _LOGGER.error("Failed to start %s '%s': %s", kind, item.id, err)
                errors.append(reason_of(err, f"{kind} '{item.id}'"))
        self.rebind_outputs()

        # Re-register all sensor EventBus listeners (clean slate)
        self._register_sensor_listeners()

        _LOGGER.info(
            "Template reload complete: %d thermostats, %d alarm panels, %d gate covers",
            len(self._thermostats.items),
            len(self._alarms.items),
            len(self._gates.items),
        )
        if errors:
            raise EntriesFailed(errors)

    # -- Internal helpers ----------------------------------------------------

    def _register_sensor_listeners(self) -> None:
        """Register (or re-register) EventBus listeners for all sensor → thermostat mappings."""
        event_bus = self._manager.event_bus

        # Remove all existing template sensor listeners
        for sensor_id in list(self._thermostats.sensor_map.keys()):
            event_bus.remove_event_listener(
                event_type="sensor",
                entity_id=sensor_id,
                listener_id=f"template_mgr_{sensor_id}",
            )

        # Re-register for current mappings (native SensorEvent sources)
        for sensor_id in self._thermostats.sensor_map:
            event_bus.add_event_listener(
                event_type="sensor",
                entity_id=sensor_id,
                listener_id=f"template_mgr_{sensor_id}",
                target=self._on_sensor_event,
            )

        _LOGGER.info(
            "Registered sensor listeners for thermostat sensor_ids: %s",
            list(self._thermostats.sensor_map.keys()),
        )
