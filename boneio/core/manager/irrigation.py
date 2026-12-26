"""Irrigation manager - handles irrigation controllers and MQTT integration."""

from __future__ import annotations

import contextlib
import copy
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from boneio.const import NEXT_VALVE, ON, PAUSE, RESUME
from boneio.core.config.config_helper import same_section
from boneio.core.config.yaml_util import ids_unread, section_as_started
from boneio.core.utils.timeperiod import parse_time_to_seconds, read_clock_time
from boneio.exceptions import FailedAtStart, Reason, StartErrors, joined, raise_failed, reason_of
from boneio.integration.homeassistant import (
    _ha_irrigation_device,
    ha_irrigation_button_message,
    ha_irrigation_event_message,
    ha_irrigation_main_switch_message,
    ha_irrigation_number_message,
    ha_irrigation_select_message,
    ha_irrigation_switch_message,
    ha_irrigation_timestamp_sensor_message,
    ha_irrigation_valve_message,
)

if TYPE_CHECKING:
    from boneio.components.irrigation import IrrigationController, IrrigationZone, WaterSource
    from boneio.components.output.basic import BasicOutput
    from boneio.core.manager import Manager

_LOGGER = logging.getLogger(__name__)


class IrrigationManager:
    """Manages irrigation controllers and their HA integration."""

    def __init__(self, manager: Manager, irrigation_config: list[dict[str, Any]]) -> None:
        self._manager = manager
        self._controllers: dict[str, IrrigationController] = {}
        # What each controller was built from, by id: the entry, which of its
        # outputs were there, and what it works without.
        self._built: dict[str, tuple[dict[str, Any], set[str], list[str]]] = {}
        self._subscribed_topics: set[str] = set()
        # Who handles each subscribed topic now. A topic is subscribed once,
        # and its messages go to whatever handler was registered last.
        self._topic_handlers: dict[str, Callable[[str, str], Awaitable[None]]] = {}
        #: Every output the entries named as the application started, also of what did not come up.
        self._named_at_start: set[str] = set()

        #: Why controllers, or parts of them, did not come up with the application.
        self.failed_at_start: FailedAtStart = {
            (section, "irrigation"): StartErrors() for section in ("irrigation", "template")
        }
        self._initialize(irrigation_config)

        _LOGGER.info("IrrigationManager initialized with %d controllers", len(self._controllers))

    def _initialize(self, irrigation_config: list[dict[str, Any]]) -> None:
        for cfg in irrigation_config:
            self._named_at_start |= self._outputs_there(cfg)
            problems: list[str] = []
            ctrl = self._build_controller(cfg, problems)
            if problems:
                section = "template" if cfg.get("platform") == "irrigation" else "irrigation"
                self.failed_at_start[section, "irrigation"].append(joined(problems, f"irrigation '{cfg.get('id') or ''}'"))
            if ctrl is None:
                continue
            self._controllers[ctrl.id] = ctrl

    def _build_controller(self, cfg: dict[str, Any], problems: list[str]) -> IrrigationController | None:
        """The controller ``cfg`` describes, without the zones and water sources that cannot work.

        What it lacks, or why there is none, is logged and added to ``problems``.
        """
        ctrl_id = str(cfg.get("id", "")).strip()
        if not ctrl_id:
            _LOGGER.error("Irrigation controller missing required field 'id': %s", cfg)
            problems.append(Reason("no id"))
            return None

        # The controller keeps its schedule's own dicts and writes into them.
        built_from = self._compared(cfg)
        told_before = len(problems)
        name = str(cfg.get("name", ctrl_id)).strip() or ctrl_id

        zones: list[IrrigationZone] = []
        for zone_cfg in cfg.get("zones", []):
            zone = self._build_zone(zone_cfg, problems)
            if zone is not None:
                zones.append(zone)

        if not zones:
            _LOGGER.warning("Irrigation controller '%s' has no valid zones", ctrl_id)
            problems.append(Reason("no zone is left", lacks=() if cfg.get("zones") else None))
            return None

        # Build water sources
        water_sources: list[WaterSource] = []
        for ws_cfg in cfg.get("water_sources", []):
            ws = self._build_water_source(ws_cfg, problems)
            if ws is not None:
                water_sources.append(ws)

        schedule = cfg.get("schedule", [])
        if not isinstance(schedule, list):
            schedule = []

        from boneio.components.irrigation import IrrigationController

        for what in self._runs_left_out(cfg):
            _LOGGER.warning("Irrigation controller '%s': %s", ctrl_id, what)
            problems.append(what)

        ctrl = IrrigationController(
            id=ctrl_id,
            name=name,
            topic_prefix=self._manager.config_helper.topic_prefix,
            message_bus=self._manager.message_bus,
            event_bus=self._manager.event_bus,
            state_manager=self._manager.state_manager,
            zones=zones,
            schedule=schedule,
            water_sources=water_sources,
            valve_open_delay_s=int(parse_time_to_seconds(cfg.get("valve_open_delay"), 0)),
            valve_overlap_s=int(parse_time_to_seconds(cfg.get("valve_overlap"), 0)),
            standby=bool(cfg.get("standby", False)),
            multiplier=float(cfg.get("multiplier", 1.0)),
            repeat=int(cfg.get("repeat", 0)),
            auto_advance=bool(cfg.get("auto_advance", True)),
            reverse=bool(cfg.get("reverse", False)),
            pause_timeout_s=int(parse_time_to_seconds(cfg.get("pause_timeout"), 1800)),
            area_id=cfg.get("area"),
        )
        self._built[ctrl_id] = built_from, self._outputs_there(cfg), problems[told_before:]
        return ctrl

    @staticmethod
    def _runs_left_out(cfg: dict[str, Any]) -> list[Reason]:
        """Which runs of the schedule the controller leaves out, as their time does not read."""
        schedule = cfg.get("schedule")
        return [
            Reason(f"schedule {number}: time '{run.get('time')}' is not HH:MM, such as 18:00: this run is left out",
                   f"schedule {number}: its time is not HH:MM, such as 18:00: this run is left out")
            for number, run in enumerate(schedule if isinstance(schedule, list) else [], 1)
            if read_clock_time(run.get("time")) is None
        ]

    @staticmethod
    def _compared(cfg: dict[str, Any]) -> dict[str, Any]:
        """``cfg`` as it is compared with another reading of it: without the area, which only the announcement reads."""
        return {key: copy.deepcopy(value) for key, value in cfg.items() if key != "area"}

    def _outputs_there(self, cfg: dict[str, Any]) -> set[str]:
        """Which of the outputs ``cfg`` names are registered now."""
        named = [str(zone.get("valve_id", "")).strip() for zone in cfg.get("zones") or []]
        for source in cfg.get("water_sources") or []:
            named += [str(output) for output in source.get("outputs") or []]
        return {name for name in named if self._manager.outputs.get_output(name) is not None}

    def _runs_as(self, ctrl_id: str, cfg: dict[str, Any]) -> bool:
        """Whether building ``cfg`` again would give the controller that runs now."""
        if ctrl_id not in self._controllers or ctrl_id not in self._built:
            return False
        built_from, there, _ = self._built[ctrl_id]
        section = "template" if cfg.get("platform") == "irrigation" else "irrigation"
        return (
            built_from.get("platform") == cfg.get("platform")
            and same_section(section, [built_from], [self._compared(cfg)])
            and there == self._outputs_there(cfg)
        )

    async def _drop(self, ctrl_id: str) -> IrrigationController:
        """Stop a controller with everything it may have on, and forget it."""
        ctrl = self._controllers[ctrl_id]
        await ctrl.full_stop()
        await self._close_leftovers(ctrl)
        del self._controllers[ctrl_id]
        self._built.pop(ctrl_id, None)
        return ctrl

    async def _close_leftovers(self, ctrl: IrrigationController) -> None:
        """Turn off the outputs of an idle controller that are on all the same.

        A restart brings a relay back as it was, but not the cycle that would
        turn it off. What another controller is using is left alone.
        """
        for output in ctrl.outputs:
            # Looked at again for each: a start may come while a relay switches.
            if not (ctrl.is_idle or ctrl.is_retired):
                return
            if output.state != ON or any(
                output.id == used.id
                for other in self._controllers.values() if other is not ctrl for used in other.outputs_in_use
            ):
                continue
            _LOGGER.warning("Irrigation '%s' is idle but its output '%s' is on, turning it off", ctrl.id, output.id)
            try:
                await output.async_turn_off()
            except Exception as err:
                _LOGGER.error("Failed to turn off output '%s': %s", output.id, err)

    async def turn_off_leftovers(self) -> None:
        """Turn off the valves and pumps a restart brought back on; once, as the application starts."""
        for ctrl in list(self._controllers.values()):
            await self._close_leftovers(ctrl)
        # And those of a controller or water source that did not come up: nothing else would.
        for output_id in self._named_at_start:
            output = self._manager.outputs.get_output(output_id)
            if output is None or output.state != ON or any(
                output_id == own.id for ctrl in self._controllers.values() for own in ctrl.outputs
            ):
                continue
            _LOGGER.warning("Output '%s' is on for an irrigation that did not come up, turning it off", output_id)
            try:
                await output.async_turn_off()
            except Exception as err:
                _LOGGER.error("Failed to turn off output '%s': %s", output_id, err)

    def _build_zone(self, zone_cfg: dict[str, Any], problems: list[str]) -> IrrigationZone | None:
        zone_id = str(zone_cfg.get("id", "")).strip()
        valve_id = str(zone_cfg.get("valve_id", "")).strip()

        if not zone_id or not valve_id:
            _LOGGER.error("Irrigation zone missing required fields 'id' or 'valve_id': %s", zone_cfg)
            problems.append(Reason(f"zone '{zone_id}': no id or valve_id"))
            return None

        valve: BasicOutput | None = self._manager.outputs.get_output(valve_id)
        if valve is None:
            _LOGGER.error("Irrigation zone '%s': valve '%s' not found", zone_id, valve_id)
            problems.append(Reason(f"zone '{zone_id}': valve '{valve_id}' not found", lacks=[valve_id]))
            return None

        # Home Assistant, the panel and the MCP tools set durations in whole
        # minutes, so a minute is the shortest run a zone is given.
        run_duration = int(parse_time_to_seconds(zone_cfg.get("run_duration"), 60))
        if run_duration < 60:
            _LOGGER.warning(
                "Irrigation zone '%s': run_duration %ds is below the 1 min minimum, running it for 60s",
                zone_id,
                run_duration,
            )
            run_duration = 60

        run_every_n = int(zone_cfg.get("run_every_n", 1))
        run_every_n = max(1, run_every_n)

        from boneio.components.irrigation import IrrigationZone

        return IrrigationZone(
            id=zone_id,
            name=str(zone_cfg.get("name", zone_id)),
            valve=valve,
            run_duration=run_duration,
            enabled=bool(zone_cfg.get("enabled", True)),
            run_every_n=run_every_n,
        )

    def _build_water_source(self, ws_cfg: dict[str, Any], problems: list[str]) -> WaterSource | None:
        """Build a WaterSource from config.

        Args:
            ws_cfg: Water source configuration dict.
            problems: Why there is none is added here.

        Returns:
            WaterSource instance or None if config is invalid.
        """
        ws_id = str(ws_cfg.get("id", "")).strip()
        if not ws_id:
            _LOGGER.error("Water source missing required field 'id': %s", ws_cfg)
            problems.append(Reason("water source '': no id"))
            return None

        name = str(ws_cfg.get("name", ws_id)).strip() or ws_id

        output_ids = ws_cfg.get("outputs", [])
        if not isinstance(output_ids, list) or not output_ids:
            _LOGGER.error("Water source '%s' must have at least one output", ws_id)
            problems.append(Reason(f"water source '{ws_id}': no outputs"))
            return None

        outputs = []
        for oid in output_ids:
            output = self._manager.outputs.get_output(str(oid))
            if output is None:
                _LOGGER.error("Water source '%s': output '%s' not found", ws_id, oid)
                problems.append(Reason(f"water source '{ws_id}': output '{oid}' not found", lacks=[str(oid)]))
                return None
            outputs.append(output)

        from boneio.components.irrigation import WaterSource

        return WaterSource(
            id=ws_id,
            name=name,
            outputs=outputs,
            output_start_delay_s=int(parse_time_to_seconds(ws_cfg.get("output_start_delay"), 0)),
            output_stop_delay_s=int(parse_time_to_seconds(ws_cfg.get("output_stop_delay"), 0)),
            pump_start_pump_delay_s=int(parse_time_to_seconds(ws_cfg.get("pump_start_pump_delay"), 0)),
            pump_start_valve_delay_s=int(parse_time_to_seconds(ws_cfg.get("pump_start_valve_delay"), 0)),
            pump_stop_pump_delay_s=int(parse_time_to_seconds(ws_cfg.get("pump_stop_pump_delay"), 0)),
            pump_stop_valve_delay_s=int(parse_time_to_seconds(ws_cfg.get("pump_stop_valve_delay"), 0)),
            pump_switch_off_during_valve_open_delay=bool(ws_cfg.get("pump_switch_off_during_valve_open_delay", False)),
        )

    @property
    def controllers(self) -> dict[str, IrrigationController]:
        return self._controllers

    async def send_ha_autodiscovery(self) -> None:
        for ctrl in self._controllers.values():
            self._publish_discovery(ctrl)

    async def start(self) -> None:
        """Start irrigation controllers — called once on first MQTT connection.

        Subscribes MQTT command topics, starts schedule tasks, and publishes
        initial states.
        """
        for ctrl in self._controllers.values():
            await self._subscribe_controller(ctrl)
            ctrl.start_schedules()
            await ctrl.publish_all_states()
            _LOGGER.info(
                "Irrigation controller '%s' started with %d schedule(s), %d zone(s)",
                ctrl.id,
                len(ctrl._schedule),
                len(ctrl.zones),
            )

    async def reconnect(self) -> None:
        """Handle MQTT (re-)connect — re-subscribe topics and re-publish states.

        On **first connection** (no schedule tasks running yet), schedule tasks
        are started for each controller.  On subsequent MQTT reconnects the
        existing schedule tasks are left untouched — they are long-lived
        ``asyncio.Task``s that sleep until the next fire time.  Restarting
        them would cancel the pending sleep and recalculate the next fire time
        from "now", potentially skipping a schedule that was about to fire.
        """
        # Detect first connection: if any controller has no schedule tasks yet,
        # we treat this as the initial start.
        first_connect = any(
            ctrl._schedule and not ctrl._schedule_tasks
            for ctrl in self._controllers.values()
        )
        if first_connect:
            _LOGGER.info("Irrigation: first MQTT connection — starting schedule tasks")
        else:
            _LOGGER.info("Irrigation MQTT reconnect: re-subscribing topics and re-publishing states")

        for ctrl in self._controllers.values():
            await self._subscribe_controller(ctrl)
            if first_connect and ctrl._schedule and not ctrl._schedule_tasks:
                ctrl.start_schedules()
            await ctrl.publish_all_states()

    async def stop(self) -> None:
        # The water first: a broker that is gone takes its time to answer.
        for ctrl in self._controllers.values():
            try:
                await ctrl.full_stop()
            except Exception:
                _LOGGER.exception("Failed to stop irrigation controller '%s'", ctrl.id)

        for topic in list(self._subscribed_topics):
            with contextlib.suppress(Exception):
                await self._manager.message_bus.unsubscribe_and_stop_listen(topic, self._dispatch)
        self._subscribed_topics.clear()
        self._topic_handlers.clear()

    async def reload_irrigation(self) -> None:
        """Reload irrigation configuration from file.

        Handles adding, removing, and updating irrigation controllers
        without requiring a full application restart. A controller is built
        anew only if that gives something else than what runs: its
        configuration changed, or an output it names appeared or is gone. Any
        other waters on, and is only announced and published again; so does,
        as it was, the controller of an entry that does not read.

        Raises:
            ReloadFailed: Some controllers, or parts of them, do not work, by
                the section their entry is in. Raised at the end: the others
                are reloaded.
        """
        _LOGGER.info("Reloading irrigation configuration")

        config = self._manager._config_helper.get_config()
        failed: dict[tuple[str, str], list[str]] = {}
        # From the section of its own, then from the template section
        templates = config.get("template") or []
        written: list[dict[str, Any]] = []
        new_irrigation_config: list[tuple[str, dict[str, Any]]] = []
        for section, listed in (
            ("irrigation", config.get("irrigation") or []),
            ("template", [e for e in templates if e.get("platform") == "irrigation"]),
        ):
            unreadable: list[str] = []
            written += listed
            new_irrigation_config += [(section, cfg) for cfg in section_as_started(
                {section: listed}, section, unreadable, lambda e: str(e.get("id", "")).strip() in self._controllers
            )]
            if unreadable:
                failed[section, "irrigation"] = unreadable
        # A template that does not read may be a controller's, whatever its
        # platform says; TemplateManager tells of it.
        others = [e for e in templates if e.get("platform") != "irrigation" and e.get("id") in self._controllers]
        # Each on its own: an entry of another platform that reads says nothing of one with the same id that does not.
        unread = set(self._controllers) & (
            ids_unread(written, [cfg for _, cfg in new_irrigation_config])
            | ids_unread(others, section_as_started({"template": others}, "template", running=bool))
        )
        written += others
        order = dict.fromkeys(str(cfg.get("id", "")).strip() for cfg in written)

        entries: dict[str, tuple[str, dict[str, Any]]] = {}
        twice: set[str] = set()
        for section, cfg in new_irrigation_config:
            ctrl_id = str(cfg.get("id", "")).strip()
            if not ctrl_id:
                problems: list[str] = []
                self._build_controller(cfg, problems)
                failed.setdefault((section, "irrigation"), []).append(joined(problems, "irrigation ''"))
                continue
            if ctrl_id in entries:
                twice.add(ctrl_id)
            entries[ctrl_id] = section, cfg

        kept = set()
        for ctrl_id, (_, cfg) in entries.items():
            # An entry that cannot be compared is reported when it is built.
            with contextlib.suppress(Exception):
                if self._runs_as(ctrl_id, cfg):
                    kept.add(ctrl_id)

        # Every controller registers its handlers again below; whatever is
        # left without one afterwards belongs to nothing that exists. One that
        # waters on hears its commands also while another takes time to stop.
        listening = tuple(self._controllers[ctrl_id]._cmd_topic().removesuffix("set") for ctrl_id in kept | unread)
        self._topic_handlers = {
            topic: handler for topic, handler in self._topic_handlers.items() if topic.startswith(listening)
        }

        # Stop & remove deleted controllers
        for ctrl_id in set(self._controllers) - set(entries) - unread:
            _LOGGER.info("Removing irrigation controller '%s'", ctrl_id)
            # Remove HA discovery for this controller
            self._remove_discovery(await self._drop(ctrl_id))

        # Add new / update existing controllers
        for ctrl_id, (section, cfg) in entries.items():
            problems = []
            if ctrl_id in twice:
                problems.append(Reason("two controllers have this id; the last one is used"))
            try:
                if ctrl_id in kept:
                    ctrl = self._controllers[ctrl_id]
                    ctrl.area_id = cfg.get("area")
                    problems += self._built[ctrl_id][2]
                else:
                    if ctrl_id in self._controllers:
                        await self._drop(ctrl_id)
                    ctrl = self._build_controller(cfg, problems)
                if ctrl is not None:
                    self._controllers[ctrl_id] = ctrl

                    # Subscribe, publish discovery, start schedules
                    await self._subscribe_controller(ctrl)
                    self._publish_discovery(ctrl)
                    if not ctrl._schedule_tasks:
                        ctrl.start_schedules()
                    await ctrl.publish_all_states()
                    _LOGGER.info("Irrigation controller '%s' %s", ctrl_id, "runs on" if ctrl_id in kept else "reloaded")
            except Exception as err:
                _LOGGER.exception("Failed to rebuild irrigation controller '%s'", ctrl_id)
                problems.append(reason_of(err))
            if problems:
                failed.setdefault((section, "irrigation"), []).append(joined(problems, f"irrigation '{ctrl_id}'"))
        # In the order of the configuration, as the panel lists them.
        self._controllers = {ctrl_id: self._controllers[ctrl_id] for ctrl_id in order if ctrl_id in self._controllers}
        self.rebind_outputs()

        # Unsubscribe topics of controllers, zones and schedules that are gone
        stale_topics = self._subscribed_topics - self._topic_handlers.keys()
        for topic in stale_topics:
            with contextlib.suppress(Exception):
                await self._manager.message_bus.unsubscribe_and_stop_listen(topic, self._dispatch)
            self._subscribed_topics.discard(topic)

        _LOGGER.info(
            "Irrigation reload complete: %d controllers active",
            len(self._controllers),
        )
        raise_failed(failed)

    def _remove_discovery(self, ctrl: IrrigationController) -> None:
        """Remove HA discovery messages for an irrigation controller.

        Sends empty payload to discovery topics to remove entities from HA.
        """
        # Build list of discovery IDs to remove
        discovery_ids: list[tuple[str, str]] = [
            (f"{ctrl.id}", "switch"),
            (f"{ctrl.id}_skip_next_run", "switch"),
            (f"{ctrl.id}_standby", "switch"),
            (f"{ctrl.id}_multiplier", "number"),
            (f"{ctrl.id}_repeat", "number"),
            (f"{ctrl.id}_pause", "button"),
            (f"{ctrl.id}_resume", "button"),
            (f"{ctrl.id}_event", "event"),
            (f"{ctrl.id}_zone_end_time", "sensor"),
            (f"{ctrl.id}_next_run_time", "sensor"),
        ]
        if len(ctrl.water_sources) > 1:
            discovery_ids.append((f"{ctrl.id}_water_source", "select"))
        # Multi-zone-only entities
        if len(ctrl.zones) > 1:
            discovery_ids.extend([
                (f"{ctrl.id}_auto_advance", "switch"),
                (f"{ctrl.id}_reverse", "switch"),
                (f"{ctrl.id}_next_valve", "button"),
            ])
        for zone in ctrl.zones:
            discovery_ids.append((f"{ctrl.id}_zone_{zone.id}", "valve"))
            discovery_ids.append((f"{ctrl.id}_zone_{zone.id}_enabled", "switch"))
            discovery_ids.append((f"{ctrl.id}_zone_{zone.id}_duration", "number"))
        for idx in range(len(ctrl._schedule)):
            discovery_ids.append((f"{ctrl.id}_schedule_{idx}_skip", "switch"))

        for disc_id, ha_type in discovery_ids:
            self._unpublish_discovery(id=disc_id, ha_type=ha_type)

    def _unpublish_discovery(self, id: str, ha_type: str) -> None:
        """Take an entity out of Home Assistant and out of the discovery cache.

        Left in the cache, the entity would be announced again whenever Home
        Assistant comes online, and an empty payload there is resent each time.
        """
        cfg = self._manager.config_helper
        topic = f"{cfg.ha_discovery_prefix}/{ha_type}/{cfg.serial_number}/{id}/config"
        self._manager.send_message(topic=topic, payload="", retain=True)
        cfg.remove_autodiscovery_msg(ha_type, topic)

    async def _subscribe_topic(self, topic: str, handler: Callable[[str, str], Awaitable[None]]) -> None:
        """Route a command topic to handler, replacing any handler it had.

        A reload rebuilds controllers with the ids they had, on the same
        topics; the subscription stays and the new controller's handler takes
        the messages from then on.
        """
        self._topic_handlers[topic] = handler
        if topic in self._subscribed_topics:
            return
        _LOGGER.debug("Irrigation: subscribing to MQTT topic: %s → handler=%s", topic, handler.__name__)
        await self._manager.message_bus.subscribe_and_listen(topic, self._dispatch)
        self._subscribed_topics.add(topic)

    async def _dispatch(self, topic: str, payload: str) -> None:
        handler = self._topic_handlers.get(topic)
        if handler is None:
            # Between a reload dropping the old handlers and registering new ones.
            _LOGGER.debug("Irrigation: no handler for %s, dropping command", topic)
            return
        await handler(topic, payload)

    async def _subscribe_controller(self, ctrl: IrrigationController) -> None:
        async def handle_main(_topic: str, payload: str, _ctrl: IrrigationController = ctrl) -> None:
            await _ctrl.handle_main_command(payload)

        await self._subscribe_topic(ctrl._cmd_topic(), handle_main)

        async def handle_auto_advance(_topic: str, payload: str, _ctrl: IrrigationController = ctrl) -> None:
            await _ctrl.set_auto_advance(payload.strip().upper() == ON)

        async def handle_reverse(_topic: str, payload: str, _ctrl: IrrigationController = ctrl) -> None:
            await _ctrl.set_reverse(payload.strip().upper() == ON)

        async def handle_multiplier(_topic: str, payload: str, _ctrl: IrrigationController = ctrl) -> None:
            try:
                val = float(payload)
            except (TypeError, ValueError):
                return
            await _ctrl.set_multiplier(val)

        async def handle_repeat(_topic: str, payload: str, _ctrl: IrrigationController = ctrl) -> None:
            try:
                val = float(payload)
            except (TypeError, ValueError):
                return
            await _ctrl.set_repeat(val)

        async def handle_skip_next(_topic: str, payload: str, _ctrl: IrrigationController = ctrl) -> None:
            await _ctrl.set_skip_next_run(payload.strip().upper() == ON)

        async def handle_standby(_topic: str, payload: str, _ctrl: IrrigationController = ctrl) -> None:
            await _ctrl.set_standby(payload.strip().upper() == ON)

        # Subscribe multi-zone-only MQTT handlers
        if len(ctrl.zones) > 1:
            await self._subscribe_topic(ctrl._setting_cmd_topic("auto_advance"), handle_auto_advance)
            await self._subscribe_topic(ctrl._setting_cmd_topic("reverse"), handle_reverse)
        await self._subscribe_topic(ctrl._setting_cmd_topic("multiplier"), handle_multiplier)
        await self._subscribe_topic(ctrl._setting_cmd_topic("repeat"), handle_repeat)
        await self._subscribe_topic(ctrl._setting_cmd_topic("skip_next_run"), handle_skip_next)
        await self._subscribe_topic(ctrl._setting_cmd_topic("standby"), handle_standby)

        # Water source select handler
        if ctrl.water_sources:

            async def handle_water_source(_topic: str, payload: str, _ctrl: IrrigationController = ctrl) -> None:
                await _ctrl.set_water_source(payload.strip())

            await self._subscribe_topic(ctrl._setting_cmd_topic("water_source"), handle_water_source)

        for zone in ctrl.zones:

            async def handle_zone(
                _topic: str, payload: str, _ctrl: IrrigationController = ctrl, _zone_id: str = zone.id
            ) -> None:
                await _ctrl.handle_zone_command(_zone_id, payload)

            async def handle_zone_enable(
                _topic: str, payload: str, _ctrl: IrrigationController = ctrl, _zone_id: str = zone.id
            ) -> None:
                await _ctrl.set_zone_enabled(_zone_id, payload.strip().upper() == ON)

            async def handle_zone_duration(
                _topic: str, payload: str, _ctrl: IrrigationController = ctrl, _zone_id: str = zone.id
            ) -> None:
                await _ctrl.handle_zone_duration_command(_zone_id, payload)

            await self._subscribe_topic(ctrl._zone_cmd_topic(zone.id), handle_zone)
            await self._subscribe_topic(ctrl._setting_cmd_topic(f"zone/{zone.id}/enabled"), handle_zone_enable)
            await self._subscribe_topic(ctrl._zone_duration_cmd_topic(zone.id), handle_zone_duration)

        for idx, _schedule in enumerate(ctrl._schedule):

            async def handle_sched_skip(
                _topic: str, payload: str, _ctrl: IrrigationController = ctrl, _idx: int = idx
            ) -> None:
                await _ctrl.set_schedule_skip(_idx, payload.strip().upper() == ON)

            await self._subscribe_topic(ctrl._schedule_skip_cmd_topic(idx), handle_sched_skip)

    def _publish_discovery(self, ctrl: IrrigationController) -> None:
        from boneio.components.irrigation.controller import (
            MULTIPLIER_MAX,
            MULTIPLIER_MIN,
            REPEAT_MAX,
            REPEAT_MIN,
            ZONE_DURATION_MAX_MINUTES,
            ZONE_DURATION_MIN_MINUTES,
        )

        cfg = self._manager.config_helper
        # Resolve area name for HA suggested_area
        area_name = cfg.get_area_name(ctrl.area_id) if ctrl.area_id else None
        device = _ha_irrigation_device(ctrl.id, ctrl.name, cfg, area=ctrl.area_id, area_name=area_name)

        def _pub(id: str, ha_type: str, payload: dict | str) -> None:
            """Publish discovery with area-enriched device info."""
            if isinstance(payload, dict) and "device" in payload:
                payload["device"] = device
            self._manager.publish_ha_discovery(id=id, ha_type=ha_type, payload=payload)

        _pub(
            id=f"{ctrl.id}",
            ha_type="switch",
            payload=ha_irrigation_main_switch_message(ctrl.id, ctrl.name, cfg),
        )

        # Multi-zone-only switches: auto_advance, reverse
        if len(ctrl.zones) > 1:
            _pub(
                id=f"{ctrl.id}_auto_advance",
                ha_type="switch",
                payload=ha_irrigation_switch_message(
                    ctrl.id,
                    ctrl.name,
                    suffix="auto_advance",
                    name=f"{ctrl.name} Auto Advance",
                    config_helper=cfg,
                ),
            )

            _pub(
                id=f"{ctrl.id}_reverse",
                ha_type="switch",
                payload=ha_irrigation_switch_message(
                    ctrl.id,
                    ctrl.name,
                    suffix="reverse",
                    name=f"{ctrl.name} Reverse",
                    config_helper=cfg,
                ),
            )

        _pub(
            id=f"{ctrl.id}_skip_next_run",
            ha_type="switch",
            payload=ha_irrigation_switch_message(
                ctrl.id,
                ctrl.name,
                suffix="skip_next_run",
                name=f"{ctrl.name} Skip Next Run",
                config_helper=cfg,
            ),
        )

        _pub(
            id=f"{ctrl.id}_standby",
            ha_type="switch",
            payload=ha_irrigation_switch_message(
                ctrl.id,
                ctrl.name,
                suffix="standby",
                name=f"{ctrl.name} Standby",
                config_helper=cfg,
            ),
        )

        _pub(
            id=f"{ctrl.id}_multiplier",
            ha_type="number",
            payload=ha_irrigation_number_message(
                ctrl.id,
                ctrl.name,
                suffix="multiplier",
                name=f"{ctrl.name} Multiplier",
                min_val=MULTIPLIER_MIN,
                max_val=MULTIPLIER_MAX,
                step=0.1,
                unit="x",
                config_helper=cfg,
            ),
        )

        _pub(
            id=f"{ctrl.id}_repeat",
            ha_type="number",
            payload=ha_irrigation_number_message(
                ctrl.id,
                ctrl.name,
                suffix="repeat",
                name=f"{ctrl.name} Repeat",
                min_val=REPEAT_MIN,
                max_val=REPEAT_MAX,
                step=1,
                unit="",
                config_helper=cfg,
            ),
        )

        # Multi-zone-only button: next_valve
        if len(ctrl.zones) > 1:
            _pub(
                id=f"{ctrl.id}_next_valve",
                ha_type="button",
                payload=ha_irrigation_button_message(
                    ctrl.id,
                    ctrl.name,
                    suffix="next_valve",
                    name=f"{ctrl.name} Next Valve",
                    payload_press=NEXT_VALVE,
                    config_helper=cfg,
                ),
            )

        _pub(
            id=f"{ctrl.id}_pause",
            ha_type="button",
            payload=ha_irrigation_button_message(
                ctrl.id,
                ctrl.name,
                suffix="pause",
                name=f"{ctrl.name} Pause",
                payload_press=PAUSE,
                config_helper=cfg,
            ),
        )

        _pub(
            id=f"{ctrl.id}_resume",
            ha_type="button",
            payload=ha_irrigation_button_message(
                ctrl.id,
                ctrl.name,
                suffix="resume",
                name=f"{ctrl.name} Resume",
                payload_press=RESUME,
                config_helper=cfg,
            ),
        )

        for zone in ctrl.zones:
            # Remove stale switch discovery (migration from switch → valve)
            self._unpublish_discovery(id=f"{ctrl.id}_zone_{zone.id}", ha_type="switch")
            _pub(
                id=f"{ctrl.id}_zone_{zone.id}",
                ha_type="valve",
                payload=ha_irrigation_valve_message(
                    ctrl.id,
                    ctrl.name,
                    suffix=f"zone/{zone.id}",
                    name=f"{ctrl.name} {zone.name}",
                    config_helper=cfg,
                ),
            )

            _pub(
                id=f"{ctrl.id}_zone_{zone.id}_enabled",
                ha_type="switch",
                payload=ha_irrigation_switch_message(
                    ctrl.id,
                    ctrl.name,
                    suffix=f"zone/{zone.id}/enabled",
                    name=f"{ctrl.name} {zone.name} Enabled",
                    config_helper=cfg,
                ),
            )

            # Duration max: configured time + 20min, clamped to [30, 120]
            zone_duration_min = max(1, round(zone.run_duration / 60))
            duration_max = min(ZONE_DURATION_MAX_MINUTES, max(30, zone_duration_min + 20))

            _pub(
                id=f"{ctrl.id}_zone_{zone.id}_duration",
                ha_type="number",
                payload=ha_irrigation_number_message(
                    ctrl.id,
                    ctrl.name,
                    suffix=f"zone/{zone.id}/duration",
                    name=f"{ctrl.name} {zone.name} Duration",
                    min_val=ZONE_DURATION_MIN_MINUTES,
                    max_val=duration_max,
                    step=1,
                    unit="min",
                    config_helper=cfg,
                ),
            )

            # Remove stale per-zone next_run sensor (migrated to valve attributes)
            if zone.run_every_n > 1:
                self._unpublish_discovery(
                    id=f"{ctrl.id}_zone_{zone.id}_next_run", ha_type="sensor"
                )

        for idx, _schedule in enumerate(ctrl._schedule):
            _pub(
                id=f"{ctrl.id}_schedule_{idx}_skip",
                ha_type="switch",
                payload=ha_irrigation_switch_message(
                    ctrl.id,
                    ctrl.name,
                    suffix=f"schedule/{idx}/skip",
                    name=f"{ctrl.name} Schedule {idx + 1} Skip",
                    config_helper=cfg,
                ),
            )

        # Zone end time sensor — HA shows countdown automatically
        _pub(
            id=f"{ctrl.id}_zone_end_time",
            ha_type="sensor",
            payload=ha_irrigation_timestamp_sensor_message(
                ctrl.id,
                ctrl.name,
                suffix="zone_end_time",
                name=f"{ctrl.name} Zone End Time",
                config_helper=cfg,
            ),
        )

        # Next scheduled run time sensor
        _pub(
            id=f"{ctrl.id}_next_run_time",
            ha_type="sensor",
            payload=ha_irrigation_timestamp_sensor_message(
                ctrl.id,
                ctrl.name,
                suffix="next_run_time",
                name=f"{ctrl.name} Next Run",
                config_helper=cfg,
                icon="mdi:calendar-clock",
            ),
        )

        # Water source select — only when multiple sources exist
        if len(ctrl.water_sources) > 1:
            _pub(
                id=f"{ctrl.id}_water_source",
                ha_type="select",
                payload=ha_irrigation_select_message(
                    ctrl.id,
                    ctrl.name,
                    options=[ws.id for ws in ctrl.water_sources],
                    config_helper=cfg,
                ),
            )

        # Event entity — fires on interlock faults, cycle completions, etc.
        _pub(
            id=f"{ctrl.id}_event",
            ha_type="event",
            payload=ha_irrigation_event_message(
                ctrl.id,
                ctrl.name,
                config_helper=cfg,
            ),
        )

    def rebind_outputs(self) -> None:
        """Point zones and water sources at the outputs registered now.

        Called after an output reload, which rebuilds outputs as new objects.
        It stops nothing: a running cycle carries on with the current valves.
        """
        outputs = self._manager.outputs
        for ctrl in self._controllers.values():
            for zone in ctrl.zones:
                zone.valve = outputs.resolve_current(zone.valve, holder=f"Irrigation zone '{zone.id}'")
            for water_source in ctrl.water_sources:
                water_source.outputs[:] = [
                    outputs.resolve_current(o, holder=f"Water source '{water_source.id}'")
                    for o in water_source.outputs
                ]
