"""Alarm panel sub-manager for TemplateManager."""
from __future__ import annotations

import copy
import logging
from typing import TYPE_CHECKING, Any

from boneio.components.template.alarm_panel import (
    AlarmOutput,
    AlarmPinCode,
    AlarmZone,
    BoneIOAlarmPanel,
    ZoneInput,
)
from boneio.const import ALARM_CONTROL_PANEL
from boneio.core.state.manager import ALARM_PHASE_SECTION
from boneio.core.utils.timeperiod import parse_time_to_seconds
from boneio.exceptions import NotApplied, Reason, joined

if TYPE_CHECKING:
    from boneio.core.manager.manager import Manager

_LOGGER = logging.getLogger(__name__)


def _hash_plain_codes(template_list: list) -> bool:
    """Hash the plain-text PIN codes of alarm panels in a template list.

    Args:
        template_list: ``template`` section entries, changed in place.

    Returns:
        True if any code was hashed.
    """
    changed = False
    for entry in template_list:
        if not isinstance(entry, dict) or entry.get("platform") != "alarm_control_panel":
            continue
        for code_cfg in entry.get("codes", []):
            raw = str(code_cfg.get("code", ""))
            if raw and not AlarmPinCode._is_sha256(raw):
                code_cfg["code"] = AlarmPinCode.hash_code(raw)
                changed = True
    return changed


def _hash_codes_in_file(config_file: str) -> None:
    """Write each plain PIN code of an alarm as its hash, in its own place; every other byte stays.

    One behind ``!secret`` is written in place of the reference. Codes that
    are in another file than the section are written with the whole section.
    """
    import yaml

    from boneio.core.config.migrations import edit_scalars, in_place_of
    from boneio.core.config.write_lock import CONFIG_WRITE_LOCK
    from boneio.core.config.yaml_patch import quote_scalar, read_plain
    from boneio.core.config.yaml_util import _load_secrets_for, edit_config_section

    secrets = _load_secrets_for(config_file)

    def with_secrets(entry: dict) -> dict:
        """The entry as :func:`read_plain` gives it, with what ``!secret`` codes stand for."""
        for code in entry.get("codes") or []:
            if isinstance(code, dict) and isinstance(held := code.get("code"), tuple) and held[0] == "!secret":
                code["code"] = secrets.get(held[1], "")
        return entry

    def hashed(content: dict) -> dict:
        entries = [with_secrets(entry) for entry in content.get("template") or [] if isinstance(entry, dict)]
        _hash_plain_codes(entries)
        return content

    def change(_section: str, node: yaml.Node) -> list[tuple[int, int, str]]:
        edits = []
        for item in node.value if isinstance(node, yaml.SequenceNode) else []:
            held = {key.value: value for key, value in item.value} if isinstance(item, yaml.MappingNode) else {}
            codes = held.get("codes")
            if not isinstance(codes, yaml.SequenceNode) or not isinstance(entry := read_plain(item), dict):
                continue
            before = with_secrets(entry)
            after = copy.deepcopy(before)
            _hash_plain_codes([after])
            for code, was, now in zip(codes.value, before["codes"], after["codes"], strict=True):
                if was != now:
                    edits += [in_place_of(value, quote_scalar(now["code"])) for key, value in code.value if key.value == "code"]
        return edits

    with CONFIG_WRITE_LOCK:
        edit_scalars(config_file, ("template",), change, hashed)

        # The file from its own section: the running one has the schema's
        # defaults filled in, and writing it back put them into the file.
        def left(file_config: dict) -> tuple[str | None, None]:
            return ("template" if _hash_plain_codes(file_config.get("template") or []) else None), None

        edit_config_section(config_file, left)


class AlarmManager:
    """Manages alarm panel template entities.

    Args:
        manager: Reference to the main Manager.
    """

    def __init__(self, manager: Manager) -> None:
        self._manager = manager
        self._items: list[BoneIOAlarmPanel] = []
        self._input_map: dict[str, list[BoneIOAlarmPanel]] = {}

    @property
    def items(self) -> list[BoneIOAlarmPanel]:
        """All configured alarm panels."""
        return self._items

    @property
    def input_map(self) -> dict[str, list[BoneIOAlarmPanel]]:
        """Input ID → alarm panel mapping (used by TemplateManager for event routing)."""
        return self._input_map

    def get(self, entity_id: str) -> BoneIOAlarmPanel | None:
        """Get alarm panel by ID.

        Args:
            entity_id: Alarm panel entity ID.

        Returns:
            BoneIOAlarmPanel or None if not found.
        """
        for a in self._items:
            if a.id == entity_id:
                return a
        return None

    # -- Configuration -------------------------------------------------------

    def configure(self, config: dict[str, Any]) -> None:
        """Configure an alarm panel from YAML config.

        Args:
            config: Alarm panel configuration dictionary. It holds the codes,
                so neither a log line nor an error may quote it.

        An output it names that is not there is no error: see
        :meth:`BoneIOAlarmPanel.rebind_outputs` and :meth:`without_outputs`.

        Raises:
            ValueError: It cannot work; the text says why.
        """
        entity_id: str = config.get("id", "")
        name: str = config.get("name") or entity_id
        area = config.get("area")

        if not entity_id:
            raise NotApplied("no id")

        # Parse time periods
        arming_time_s = parse_time_to_seconds(config.get("arming_time"), 30.0)
        delay_time_s = parse_time_to_seconds(config.get("delay_time"), 30.0)
        trigger_time_s = parse_time_to_seconds(config.get("trigger_time"), 300.0)

        # Parse outputs
        alarm_outputs: list[AlarmOutput] = []
        named_outputs: list[tuple[str, str]] = []
        for out_cfg in config.get("outputs", []):
            out_id = out_cfg.get("id", "")
            out_type = out_cfg.get("type", "siren")
            named_outputs.append((out_id, out_type))
            output = self._manager.outputs.get_output(out_id)
            if output is None:
                _LOGGER.error("Alarm %s: output '%s' not found", entity_id, out_id)
                continue
            alarm_outputs.append(AlarmOutput(output=output, output_type=out_type))

        # Parse zones
        zones: list[AlarmZone] = []
        for zone_cfg in config.get("zones", []):
            zone_name = zone_cfg.get("name", "unnamed")
            arm_modes = zone_cfg.get("arm_modes", ["armed_away"])
            entry_delay = zone_cfg.get("entry_delay", False)

            # Parse inputs — support both formats:
            #   inputs: ["in_01", "in_02"]              (plain string, default NC)
            #   inputs: [{id: in_01, type: normally_closed}, ...]
            #   inputs: [{id: remote_sensor, source: remote, on_disconnect: ignore}, ...]
            zone_inputs: list[ZoneInput] = []
            for inp_cfg in zone_cfg.get("inputs", []):
                if isinstance(inp_cfg, str):
                    zone_inputs.append(ZoneInput(input_id=inp_cfg))
                elif isinstance(inp_cfg, dict):
                    zone_inputs.append(ZoneInput(
                        input_id=inp_cfg.get("id", ""),
                        wiring=inp_cfg.get("type", "normally_closed"),
                        source=inp_cfg.get("source", "local"),
                        on_disconnect=inp_cfg.get("on_disconnect", "ignore"),
                    ))

            zones.append(AlarmZone(
                name=zone_name,
                inputs=zone_inputs,
                arm_modes=arm_modes,
                entry_delay=entry_delay,
            ))

        if not zones:
            _LOGGER.warning("Alarm %s has no zones configured", entity_id)

        # Parse PIN codes — auto-migrate plain-text to SHA-256 hashes
        pin_codes: list[AlarmPinCode] = []
        needs_hash_migration = False
        for code_cfg in config.get("codes", []):
            pin_name = code_cfg.get("name", "")
            pin_code = str(code_cfg.get("code", ""))
            if pin_code:
                if not AlarmPinCode._is_sha256(pin_code):
                    needs_hash_migration = True
                pin_codes.append(AlarmPinCode(name=pin_name, code_or_hash=pin_code))

        if needs_hash_migration:
            self._migrate_codes_to_hashes(pin_codes)

        code_arm_required = config.get("code_arm_required", False)
        allow_frontend_control = config.get("allow_frontend_control", False)

        alarm = BoneIOAlarmPanel(
            id=entity_id,
            name=name,
            message_bus=self._manager.message_bus,
            event_bus=self._manager.event_bus,
            topic_prefix=self._manager.config_helper.topic_prefix,
            zones=zones,
            outputs=alarm_outputs,
            input_manager=self._manager.inputs,
            codes=pin_codes,
            code_arm_required=code_arm_required,
            allow_frontend_control=allow_frontend_control,
            arming_time_s=arming_time_s,
            delay_time_s=delay_time_s,
            trigger_time_s=trigger_time_s,
            area=area,
            state_manager=self._manager.state_manager,
        )

        alarm.named_outputs = named_outputs
        alarm.leave_off = self._manager.outputs.leave_off
        alarm.sounds_elsewhere = lambda output_id: any(
            a is not alarm and a.sounds(output_id) for a in self._items
        )

        self._items.append(alarm)

        # Register input → alarm mapping
        for zone in zones:
            for input_id in zone.input_ids:
                if input_id not in self._input_map:
                    self._input_map[input_id] = []
                self._input_map[input_id].append(alarm)

        # Sync initial input states so _check_zones_clear has live data
        self._sync_initial_input_states(zones)

        # Publish HA discovery
        self._publish_discovery(alarm)

        _LOGGER.info(
            "Configured alarm panel '%s' (%d zones, %d outputs, %d PIN codes)",
            entity_id, len(zones), len(alarm_outputs), len(pin_codes),
        )

    def without_outputs(self) -> list[Reason]:
        """Which outputs the alarms work without, though the configuration names them."""
        return [
            joined([Reason(f"output '{output_id}' not found", "an output it names is not found", lacks=[output_id])],
                   f"alarm panel '{alarm.id}'")
            for alarm in self._items for output_id in alarm.missing_outputs
        ]

    def run_on(self, alarm: BoneIOAlarmPanel, config: dict[str, Any]) -> None:
        """Take from ``config`` what an alarm built from the same one does not have yet.

        Args:
            alarm: The alarm that keeps running.
            config: Its entry as read now; its codes may be plain again.
        """
        # Not among what is compared: it takes no other alarm.
        alarm._allow_frontend_control = config.get("allow_frontend_control", False)
        if _hash_plain_codes([copy.deepcopy(config)]):
            self._migrate_codes_to_hashes(alarm.codes)

    # -- Initial state sync --------------------------------------------------

    def _sync_initial_input_states(self, zones: list) -> None:
        """Ask InputManager to re-send current state for local alarm zone inputs.

        Remote inputs are skipped — they have no GPIO and receive state
        via their protocol (ESPHome API, MQTT, etc.).

        Args:
            zones: List of AlarmZone instances with input IDs.
        """
        input_mgr = self._manager.inputs
        seen: set[str] = set()
        for zone in zones:
            for zone_input in zone.inputs:
                if zone_input.is_remote:
                    continue
                if zone_input.input_id not in seen:
                    seen.add(zone_input.input_id)
                    input_mgr.send_current_state_for_input(zone_input.input_id)

    # -- After a restart -----------------------------------------------------

    def left_without_an_alarm(self, configured: set[str]) -> list[Any]:
        """The outputs that alarms before the restart turned on and none here turns off.

        The stored phase of an alarm that is not configured any more is
        dropped. One that is but did not come up may go on another time.

        Args:
            configured: The ids of the alarms in the configuration.
        """
        states = self._manager.state_manager
        left = []
        for entity_id, stored in list((states.state.get(ALARM_PHASE_SECTION) or {}).items()):
            alarm = self.get(entity_id)
            own = {o.output.id for o in alarm.outputs} if alarm else set()
            named = stored.get("outputs") if isinstance(stored, dict) else None
            for output_id in named or []:
                output = self._manager.outputs.get_output(output_id)
                if output is None and alarm is None and entity_id not in configured:
                    self._manager.outputs.leave_off(output_id)
                elif output_id not in own:
                    left.append(output)
            if entity_id not in configured:
                _LOGGER.info("Alarm '%s' is not configured any more, dropping what it was doing", entity_id)
                states.del_attribute(attr_type=ALARM_PHASE_SECTION, attribute=entity_id)
                states.write_now()
        return [output for output in left if output is not None]

    # -- Removal -------------------------------------------------------------

    async def remove(self, entity_id: str) -> None:
        """Remove an alarm panel: stop MQTT, remove input mappings, remove HA discovery.

        Args:
            entity_id: Alarm panel entity ID to remove.
        """
        alarm = self.get(entity_id)
        if not alarm:
            return

        _LOGGER.info("Removing alarm panel '%s'", entity_id)
        # Remove input → alarm mappings; first, as stopping waits for relays and the broker
        for input_id in list(self._input_map.keys()):
            self._input_map[input_id] = [
                a for a in self._input_map[input_id] if a is not alarm
            ]
            if not self._input_map[input_id]:
                del self._input_map[input_id]

        await alarm.stop(removed=True)

        self._remove_ha_discovery(entity_id)
        self._items = [a for a in self._items if a is not alarm]

    # -- HA Discovery --------------------------------------------------------

    def _publish_discovery(self, alarm: BoneIOAlarmPanel) -> None:
        """Publish HA autodiscovery for an alarm panel.

        Args:
            alarm: The alarm panel instance.
        """
        from boneio.integration.homeassistant import ha_alarm_panel_availability_message

        has_codes = bool(alarm.codes)
        payload = ha_alarm_panel_availability_message(
            id=alarm.id,
            name=alarm.name,
            config_helper=self._manager._config_helper,
            code="REMOTE_CODE" if has_codes else "",
            code_arm_required=alarm.code_arm_required if has_codes else False,
            area=alarm.area,
        )
        self._manager.publish_ha_discovery(
            id=alarm.id, ha_type=ALARM_CONTROL_PANEL, payload=payload
        )

    def publish_all_discovery(self) -> None:
        """Resend HA autodiscovery for all alarm panels."""
        for alarm in self._items:
            self._publish_discovery(alarm)

    def _remove_ha_discovery(self, entity_id: str) -> None:
        """Remove HA autodiscovery entries for an alarm panel.

        Args:
            entity_id: Entity ID to remove.
        """
        matching_topics = self._manager._config_helper.get_autodiscovery_topics_for_id(entity_id)
        for ha_type, topic in matching_topics:
            _LOGGER.debug("Removing HA Discovery for %s: %s", entity_id, topic)
            self._manager.send_message(topic=topic, payload=None, retain=True)
            self._manager._config_helper.remove_autodiscovery_msg(ha_type, topic)

    def _migrate_codes_to_hashes(self, pin_codes: list[AlarmPinCode]) -> None:
        """Replace plain-text PIN codes with SHA-256 hashes in the YAML config.

        Called automatically on startup when plain-text codes are detected.
        Updates the ``template`` section so that subsequent loads already
        contain hashed values.

        Args:
            pin_codes: List of AlarmPinCode objects (already hashed in memory).
        """
        try:
            config_helper = self._manager._config_helper
            # The running config, so what is in memory matches the file.
            if not _hash_plain_codes(config_helper.get_config().get("template", [])):
                return

            config_file = config_helper._config_file_path
            if config_file is None:
                _LOGGER.warning("Cannot migrate PIN codes: config_file_path not set")
                return
            _hash_codes_in_file(config_file)
            _LOGGER.info("Migrated plain-text alarm PIN codes to SHA-256 hashes in YAML")
        except Exception as err:
            _LOGGER.warning(
                "Failed to migrate alarm PIN codes to hashes: %s", err
            )
