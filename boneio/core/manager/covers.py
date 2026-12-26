"""Cover manager - handles all cover devices.

This module manages all cover devices including:
- Time-based covers
- Venetian blinds
- Cover actions and callbacks
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import TYPE_CHECKING, Any

from boneio.const import COVER, DEVICE_CLASS, ID, NAME, RESTORE_STATE, SHOW_HA, cover_actions, filter_cover_extra_data
from boneio.core.cause import caused
from boneio.core.config.yaml_util import ids_unread, section_as_started
from boneio.core.utils import TimePeriod, ensure_time_period, strip_accents
from boneio.core.utils.util import registered_id
from boneio.exceptions import CoverConfigurationException, FailedAtStart, Reason, StartErrors, goes_on, joined, raise_failed, reason_of
from boneio.integration import ha_cover_availabilty_message
from boneio.integration.homeassistant import ha_cover_with_tilt_availabilty_message, set_meta

if TYPE_CHECKING:
    from boneio.components.cover import TimeBasedCover, VenetianCover
    from boneio.components.cover.group import CoverGroup
    from boneio.core.manager import Manager

_LOGGER = logging.getLogger(__name__)

#: Cover settings the cover classes do not take: FacadeSun reads them.
FACADE_KEYS = ("facade_azimuth", "facade_min_elevation")


class CoverManager:
    """Manages all covers (time-based, venetian).

    This manager handles:
    - Cover configuration and initialization
    - Cover state management
    - Cover actions (open, close, stop, position)
    - Dynamic cover reconfiguration
    - Home Assistant autodiscovery

    Args:
        manager: Parent Manager instance
        cover_config: List of cover configurations
    """

    def __init__(
        self,
        manager: Manager,
        cover_config: list[dict],
    ):
        """Initialize cover manager."""
        self._manager = manager
        self._covers: dict[str, TimeBasedCover | VenetianCover] = {}
        # Never mixed into ``_covers``: callers loop over that and expect hardware.
        self._groups: dict[str, CoverGroup] = {}
        self._group_specs: dict[str, tuple] = {}
        self._config_covers = cover_config

        #: Why covers did not come up with the controller.
        self.failed_at_start: FailedAtStart = {(COVER, COVER): StartErrors()}
        self._configure_covers(errors=self.failed_at_start[COVER, COVER])

        _LOGGER.info("CoverManager initialized with %d covers", len(self._covers))

    @staticmethod
    def _configured_id(cfg: dict) -> str:
        """The id a cover registers under."""
        if cfg.get(ID):
            return strip_accents(str(cfg[ID]))
        return f"cover_{cfg.get('open_relay', '')}_{cfg.get('close_relay', '')}".lower().replace(" ", "_")

    def is_down(self, cover_id: str) -> bool:
        """Whether a cover or cover group is configured and did not come up: why is told of itself."""
        config = self._manager._config_helper.get_config() or {}
        known = {self._configured_id(cfg) for cfg in config.get(COVER) or () if isinstance(cfg, dict)}
        known |= self._remote_cover_ids(config)
        known |= {strip_accents(str(cfg[ID])) for cfg in config.get("cover_group") or () if isinstance(cfg, dict) and cfg.get(ID)}
        return self.get_controllable(cover_id) is None and strip_accents(str(cover_id)) in known

    def _configure_covers(self, reload_config: bool = False, errors: list[str] | None = None) -> None:
        """Configure covers.

        Args:
            reload_config: If True, reload configuration from file
            errors: What failed is added here and the other covers are
                configured; see ``goes_on``.
        """
        # Reload configuration if requested
        if reload_config:
            # Get config from ConfigHelper (already reloaded by Manager)
            config = self._manager._config_helper.get_config()
            self._config_covers = section_as_started(
                config, COVER, errors, lambda cfg: self._configured_id(cfg) in self._covers
            )
            # The discovery cache is not cleared: COVER is shared with gate
            # covers and remote covers, and the MQTT client deletes from HA
            # any discovery topic it sees that the cache does not hold.

            # Remove covers that are no longer in config: as written, since one
            # whose entry does not read goes on as it was.
            new_ids = {self._configured_id(cfg) for cfg in config.get(COVER) or []}

            # Remote covers are not in this section; they have their own reload.
            removed_ids = [
                cid
                for cid, cover in self._covers.items()
                if cid not in new_ids and not getattr(cover, "is_remote", False)
            ]
            for cid in removed_ids:
                _LOGGER.info("Cover %s removed from config, cleaning up", cid)
                cover = self._covers.pop(cid)
                self._halt_cover(cover)
                # Remove HA autodiscovery
                self._remove_cover_ha_discovery(cid)

        for _config in self._config_covers:
            # Get relay outputs for cover
            open_relay_id = str(_config.get("open_relay", ""))
            close_relay_id = str(_config.get("close_relay", ""))

            open_relay = self._manager.outputs.get_output(open_relay_id)
            close_relay = self._manager.outputs.get_output(close_relay_id)

            _id = self._configured_id(_config)

            # Get display name (falls back to ID)
            _name = _config.get(NAME) or _id

            absent = [
                Reason(f"{which} relay '{relay_id}' not found", lacks=[relay_id])
                for which, relay_id, relay in (("open", open_relay_id, open_relay), ("close", close_relay_id, close_relay))
                if not relay
            ]
            if absent:
                _LOGGER.error("Can't configure cover %s: %s", _id, joined(absent))
                if errors is not None:
                    errors.append(joined(absent, f"cover '{_id}'"))
                continue

            try:
                # Update existing cover or create new one
                if _id in self._covers:
                    _cover = self._covers[_id]
                    new_platform = _config.get("platform", "time_based")

                    # Check if platform (cover type) changed - need to recreate cover
                    current_kind = _cover.kind
                    new_kind = "venetian" if new_platform == "venetian" else "time"

                    if current_kind != new_kind:
                        # Platform changed - remove old cover and create new one
                        _LOGGER.info(
                            "Cover %s platform changed from %s to %s, recreating cover", _id, current_kind, new_kind
                        )
                        # The old object goes away: a movement it was running
                        # would otherwise keep its relay energised.
                        self._halt_cover(_cover)
                        # Remove old HA autodiscovery
                        self._remove_cover_ha_discovery(_id)
                        # Remove old cover from dict (will be recreated below)
                        del self._covers[_id]
                    else:
                        # Same platform - update name, relays, times and autodiscovery
                        _new_name = _config.get(NAME) or _id
                        if _cover._name != _new_name:
                            _LOGGER.info("Cover %s name changed: '%s' -> '%s'", _id, _cover._name, _new_name)
                            _cover._name = _new_name
                        old_open = getattr(_cover._open_relay, "id", None)
                        old_close = getattr(_cover._close_relay, "id", None)
                        if old_open != open_relay_id or old_close != close_relay_id:
                            _LOGGER.info(
                                "Cover %s relays changed: open %s->%s, close %s->%s",
                                _id,
                                old_open,
                                open_relay_id,
                                old_close,
                                close_relay_id,
                            )
                        _cover._open_relay = open_relay
                        _cover._close_relay = close_relay
                        _cover.update_config_times(_config)
                        was_shown = _cover.show_in_ha
                        old_area = _cover.area
                        self._store_ha_attributes(_cover, _config)
                        # A new area is a new HA device: take the entity off
                        # the old one first. Otherwise update in place — a
                        # removal makes HA delete the entity and recreate it.
                        if was_shown and (not _cover.show_in_ha or old_area != _cover.area):
                            self._remove_cover_ha_discovery(_id)
                        # Re-send HA autodiscovery with potentially new name/area
                        self._announce_cover(_id, _cover)
                        continue

                self._covers[_id] = self._configure_cover(
                    cover_id=_id,
                    cover_name=_name,
                    config={
                        **_config,
                        "open_relay": open_relay,
                        "close_relay": close_relay,
                    },
                    tilt_duration=_config.get("tilt_duration"),
                )

            except Exception as err:
                if not isinstance(err, CoverConfigurationException) and not goes_on(err, errors):
                    raise
                _LOGGER.error("Failed to configure cover %s: %s", _id, err)
                if errors is not None:
                    errors.append(reason_of(err, f"cover '{_id}'"))

    def _configure_cover(
        self,
        cover_id: str,
        cover_name: str,
        config: dict,
        tilt_duration: TimePeriod | None,
    ) -> TimeBasedCover | VenetianCover:
        """Configure a cover instance.

        Args:
            cover_id: Cover identifier (technical ID for MQTT topics)
            cover_name: Display name for Home Assistant
            config: Cover configuration dictionary
            tilt_duration: Tilt duration for venetian covers

        Returns:
            Configured cover instance

        Raises:
            CoverConfigurationException: If cover configuration is invalid
        """
        from boneio.components.cover import TimeBasedCover, VenetianCover

        platform = config.get("platform", "time_based")

        # Normalize time period fields — during hot-reload YAML values may
        # arrive as raw strings (e.g. "5s") instead of TimePeriod objects.
        for time_key in ("open_time", "close_time", "actuator_activation_duration", "direction_change_wait_time"):
            if time_key in config and config[time_key] is not None:
                config[time_key] = ensure_time_period(config[time_key])

        # A zero open_time/close_time leaves the cover permanently immobile: the
        # movement thread bails out before energising the relay, and from
        # position 0% even close() short-circuits, so no command can ever move
        # it again. The WebUI form rejects sub-second values, but a hand-edited
        # or imported config reaches here unchecked — say so at startup instead
        # of letting the user discover it when the blinds fail to open.
        for time_key in ("open_time", "close_time"):
            value = config.get(time_key)
            if value is not None and value.total_milliseconds == 0:
                _LOGGER.error(
                    "Cover %s has %s = 0. This cover will NOT move in that "
                    "direction — its relay is never switched. Set a non-zero "
                    "%s in the cover configuration.",
                    cover_id,
                    time_key,
                    time_key,
                )
        if tilt_duration is not None and not isinstance(tilt_duration, TimePeriod):
            tilt_duration = ensure_time_period(tilt_duration)

        def state_save(value: dict[str, float]):
            if config.get(RESTORE_STATE):
                self._manager._state_manager.save_attribute(
                    attr_type=COVER,
                    attribute=cover_id,
                    value=value,
                )

        if platform == "venetian":
            if not tilt_duration:
                raise CoverConfigurationException("Tilt duration must be configured for tilt cover.")
            _LOGGER.debug("Configuring tilt cover %s", cover_id)
            restored_state = self._manager._state_manager.get(
                attr_type=COVER, attr=cover_id, default_value={"position": 100, "tilt": 100}
            )
            if isinstance(restored_state, str):
                try:
                    restored_state = json.loads(restored_state)
                except (json.JSONDecodeError, TypeError):
                    _LOGGER.warning(
                        "Cover %s: corrupted saved state '%s', resetting to default",
                        cover_id,
                        restored_state,
                    )
                    restored_state = {"position": 100, "tilt": 100}
            if isinstance(restored_state, (float, int)):
                restored_state = {"position": restored_state, "tilt": 100}
            cover = VenetianCover(
                id=cover_id,
                name=cover_name,
                state_save=state_save,
                message_bus=self._manager._message_bus,
                event_bus=self._manager._event_bus,
                topic_prefix=self._manager._topic_prefix,
                restored_state=restored_state,
                tilt_duration=tilt_duration,
                actuator_activation_duration=config.get("actuator_activation_duration", TimePeriod(milliseconds=0)),
                **{
                    k: v
                    for k, v in config.items()
                    if k
                    not in (
                        "id",
                        "platform",
                        "actuator_activation_duration",
                        "tilt_duration",
                        RESTORE_STATE,
                        SHOW_HA,
                        DEVICE_CLASS,
                        NAME,
                        *FACADE_KEYS,
                    )
                },
            )
        elif platform == "time_based":
            _LOGGER.debug("Configuring time-based cover %s", cover_id)
            restored_state = self._manager._state_manager.get(
                attr_type=COVER, attr=cover_id, default_value={"position": 100}
            )
            if isinstance(restored_state, str):
                try:
                    restored_state = json.loads(restored_state)
                except (json.JSONDecodeError, TypeError):
                    _LOGGER.warning(
                        "Cover %s: corrupted saved state '%s', resetting to default",
                        cover_id,
                        restored_state,
                    )
                    restored_state = {"position": 100}
            if isinstance(restored_state, (float, int)):
                restored_state = {"position": restored_state}
            cover = TimeBasedCover(
                id=cover_id,
                name=cover_name,
                state_save=state_save,
                message_bus=self._manager._message_bus,
                event_bus=self._manager._event_bus,
                topic_prefix=self._manager._topic_prefix,
                restored_state=restored_state,
                **{
                    k: v
                    for k, v in config.items()
                    if k not in ("id", "platform", RESTORE_STATE, SHOW_HA, DEVICE_CLASS, NAME, *FACADE_KEYS)
                },
            )
        else:
            _LOGGER.warning("Unknown cover platform '%s' for %s, falling back to time_based", platform, cover_id)
            restored_state = self._manager._state_manager.get(
                attr_type=COVER, attr=cover_id, default_value={"position": 100}
            )
            if isinstance(restored_state, str):
                try:
                    restored_state = json.loads(restored_state)
                except (json.JSONDecodeError, TypeError):
                    _LOGGER.warning(
                        "Cover %s: corrupted saved state '%s', resetting to default",
                        cover_id,
                        restored_state,
                    )
                    restored_state = {"position": 100}
            if isinstance(restored_state, (float, int)):
                restored_state = {"position": restored_state}
            cover = TimeBasedCover(
                id=cover_id,
                name=cover_name,
                state_save=state_save,
                message_bus=self._manager._message_bus,
                event_bus=self._manager._event_bus,
                topic_prefix=self._manager._topic_prefix,
                restored_state=restored_state,
                **{
                    k: v
                    for k, v in config.items()
                    if k not in ("id", "platform", RESTORE_STATE, SHOW_HA, DEVICE_CLASS, NAME, *FACADE_KEYS)
                },
            )

        self._store_ha_attributes(cover, config)

        # Send HA autodiscovery
        self._announce_cover(cover_id, cover)

        _LOGGER.debug("Configured cover %s", cover_id)
        return cover

    @staticmethod
    def _store_ha_attributes(cover: TimeBasedCover | VenetianCover, config: dict) -> None:
        """Keep the HA discovery inputs on the cover itself.

        The cover classes don't take ``area``/``device_class`` (``area`` is
        swallowed by ``BasicMqtt``'s kwargs), yet ``send_ha_autodiscovery``
        rebuilds the payload from the cover object. Without these the rebuild
        would drop the area sub-device and the device class, and HA would move
        the cover back to the main device with the default class.
        """
        cover.area = config.get("area")
        cover.device_class = config.get(DEVICE_CLASS)
        cover.show_in_ha = config.get(SHOW_HA, True)
        # Read by FacadeSun, not by the cover: which way its window faces.
        cover.facade_azimuth = config.get("facade_azimuth")
        cover.facade_min_elevation = config.get("facade_min_elevation", 0)

    def _remove_cover_ha_discovery(self, cover_id: str) -> None:
        """Remove HA Discovery entries for a cover.

        This sends empty payloads to all discovery topics for the cover,
        which removes the entity from Home Assistant. This is needed when
        a cover's area changes.

        Args:
            cover_id: ID of the cover to remove from HA Discovery
        """
        # Only COVER: another entity type may use the same id.
        matching_topics = [
            (ha_type, topic)
            for ha_type, topic in self._manager._config_helper.get_autodiscovery_topics_for_id(cover_id)
            if ha_type == COVER
        ]
        # One hidden from HA is not in the cache; only the native API knows it.
        if not matching_topics and self._manager._config_helper.native_api_enabled is True:
            self._manager.announce_hidden(cover_id, COVER, None)

        for ha_type, topic in matching_topics:
            _LOGGER.debug("Removing HA Discovery for cover %s: %s", cover_id, topic)
            # Send empty/null payload to remove from HA (HA requires zero-length retained message)
            self._manager.send_message(topic=topic, payload=None, retain=True)
            # Remove from internal cache
            self._manager._config_helper.remove_autodiscovery_msg(ha_type, topic)

    def get_cover(self, id: str) -> TimeBasedCover | VenetianCover | None:
        """Get cover by ID.

        Args:
            id: Cover identifier

        Returns:
            Cover instance or None if not found
        """
        return self._covers.get(id)

    def get_all_covers(self) -> dict[str, TimeBasedCover | VenetianCover]:
        """Get all covers.

        Returns:
            Dictionary of all covers
        """
        return self._covers

    def get_cover_group(self, id: str) -> CoverGroup | None:
        """Get a cover group by ID, or None."""
        return self._groups.get(id)

    def get_all_cover_groups(self) -> dict[str, CoverGroup]:
        """Get all cover groups."""
        return self._groups

    def get_controllable(self, id: str) -> Any | None:
        """The cover or cover group registered under ``id``."""
        return self._covers.get(id) or self._groups.get(id)

    def _configure_cover_groups(self, reload_config: bool = False, errors: list[str] | None = None) -> None:
        """Create the groups of the ``cover_group`` section, keeping unchanged ones.

        Members are resolved by id at each use, so a member that registers
        later (a remote cover) is counted from the next ``refresh_cover_groups``.
        A group that cannot be made is added to ``errors``.
        """
        errors = [] if errors is None else errors
        config = self._manager._config_helper.get_config() or {}
        specs: dict[str, tuple[tuple, dict]] = {}
        listed = config.get("cover_group") or []
        going_on: set[str] = set()
        if reload_config:
            written = listed
            listed = section_as_started(
                config, "cover_group", errors, lambda entry: strip_accents(str(entry.get(ID))) in self._groups
            )
            going_on = {strip_accents(i) for i in ids_unread(written, listed)}
        for entry in listed:
            if not entry.get(ID):
                errors.append(Reason("cover group '': no id"))
                continue
            group_id = strip_accents(str(entry[ID]))
            if group_id in self._covers:
                _LOGGER.error("Cover group %s has the id of a cover. Omitting.", group_id)
                errors.append(Reason(f"cover group '{group_id}': a cover has this id"))
                continue
            members = tuple(registered_id(member, self.get_cover) for member in entry.get("covers") or ())
            spec = (
                members,
                str(entry.get(NAME) or group_id),
                entry.get("area"),
                entry.get(DEVICE_CLASS),
                entry.get(SHOW_HA, True),
            )
            specs[group_id] = spec

        for group_id in [gid for gid in self._groups if gid not in specs and gid not in going_on]:
            _LOGGER.info("Cover group %s removed from config, cleaning up", group_id)
            # A cover that took the id owns the discovery topic now.
            self._drop_group(group_id, remove_discovery=group_id not in self._covers)

        remote_covers = self._remote_cover_ids(config)
        for group_id, spec in specs.items():
            old = self._group_specs.get(group_id)
            if old == spec and group_id in self._groups:
                continue
            if group_id in self._groups:
                # An area change is a new HA device, hiding a removal: take the
                # old entity off. Otherwise the new payload replaces it in place.
                moved = old[2] != spec[2] or (old[4] and not spec[4])
                self._drop_group(group_id, remove_discovery=moved)
            unknown = [m for m in spec[0] if m not in self._covers and m not in remote_covers]
            if unknown:
                _LOGGER.warning("Cover group %s lists covers that are not configured: %s", group_id, ", ".join(unknown))
            self._create_group(group_id, spec)

    @staticmethod
    def _remote_cover_ids(config: dict) -> set[str]:
        """Ids the ``remote_outputs`` covers register under, whether their device is up yet or not."""
        ids = set()
        for out in config.get("remote_outputs") or ():
            if str(out.get("output_type", "")).lower() == COVER:
                derived = f"{out.get('device_id', '')}_{out.get('output_id', '')}".replace("-", "_")
                ids.add(str(out.get("id") or "").strip() or derived)
        return ids

    def _create_group(self, group_id: str, spec: tuple) -> None:
        from boneio.components.cover.group import CoverGroup

        members, name, area, device_class, show_in_ha = spec
        group = CoverGroup(
            id=group_id,
            name=name,
            members=list(members),
            event_bus=self._manager._event_bus,
            resolve=self.get_cover,
            run_command=self._manager.run_cover_command,
            area=area,
            device_class=device_class,
            show_in_ha=show_in_ha,
            on_tilt_change=lambda: self._announce_group(group_id),
            topic_prefix=self._manager._topic_prefix,
            message_bus=self._manager._message_bus,
        )
        self._groups[group_id] = group
        self._group_specs[group_id] = spec
        group.recompute()
        self._announce_cover(group_id, group)

    def _drop_group(self, group_id: str, remove_discovery: bool) -> None:
        """Forget a group: stop its listeners, and take it off HA if asked."""
        self._manager._event_bus.remove_event_listener(event_type="cover", listener_id=group_id)
        self._groups.pop(group_id, None)
        self._group_specs.pop(group_id, None)
        if remove_discovery:
            self._remove_cover_ha_discovery(group_id)

    def _announce_group(self, group_id: str) -> None:
        group = self._groups.get(group_id)
        if group is not None:
            self._announce_cover(group_id, group)

    def reload_cover_groups(self) -> None:
        """Reload the ``cover_group`` section: drop, rebuild or keep each group, then send states.

        Raises:
            ReloadFailed: Some groups cannot work. Raised at the end: the others are reloaded.
        """
        _LOGGER.info("Reloading cover groups")
        errors: list[str] = []
        self._configure_cover_groups(reload_config=True, errors=errors)
        without = self.refresh_cover_groups()
        # Kept groups send nothing on recompute; the panel drops what it is not sent again.
        with caused(None):
            self._broadcast_group_states()
        raise_failed({("cover_group", "cover_group"): errors, ("cover_group", "group_members"): without})

    def refresh_cover_groups(self) -> list[Reason]:
        """Recompute every group, after covers were added, removed or replaced.

        One whose members became, or stopped being, all this controller's own
        is announced again: the native API passes on only those that are.

        Returns:
            The groups left with no cover at all. A remote cover counts while
            it is configured, and one with some of its covers works with those.
        """
        native_api = self._manager._config_helper.native_api_enabled is True
        for group_id, group in self._groups.items():
            group.recompute()
            if native_api and group.announced_own != self._only_own_members(group):
                self._announce_cover(group_id, group)
        config = self._manager._config_helper.get_config() or {}
        configured = {strip_accents(str(entry[ID])) for entry in config.get("cover_group") or () if isinstance(entry, dict) and entry.get(ID)}
        there = self._remote_cover_ids(config) | self._covers.keys()
        return [
            Reason(f"cover group '{group_id}': none of its covers exists: {', '.join(group.members)}",
                   lacks=() if all(map(self.is_down, group.members)) else None)
            for group_id, group in self._groups.items()
            if group_id in configured and there.isdisjoint(group.members)
        ]

    def _only_own_members(self, group: CoverGroup) -> bool:
        """Whether every member is registered now and is a cover of this controller, not a remote one."""
        members = [self.get_cover(member_id) for member_id in group.members]
        return all(member is not None and not getattr(member, "is_remote", False) for member in members)

    @staticmethod
    def _halt_cover(cover: Any) -> None:
        """Stop a cover that is being dropped and de-energise both relays.

        Synchronous: a reload may run without a usable event loop for the
        cover's own async stop.
        """
        try:
            if hasattr(cover, "_stop_event"):
                cover._stop_event.set()
            if (
                hasattr(cover, "_movement_thread")
                and cover._movement_thread
                and cover._movement_thread.is_alive()
            ):
                cover._movement_thread.join(timeout=1.0)
            if hasattr(cover, "_open_relay"):
                cover._open_relay.turn_off()
            if hasattr(cover, "_close_relay"):
                cover._close_relay.turn_off()
        except Exception:
            _LOGGER.exception("Could not stop cover %s", getattr(cover, "id", "?"))

    def rebind_outputs(self) -> None:
        """Point each cover at the relays registered now under their ids.

        Called after an output reload, which rebuilds the relays as new
        objects. A movement already running keeps the relay it started with.
        """
        outputs = self._manager.outputs
        for cover in self._covers.values():
            if getattr(cover, "is_remote", False):
                continue
            holder = f"Cover '{cover.id}'"
            cover._open_relay = outputs.resolve_current(cover._open_relay, holder=holder)
            cover._close_relay = outputs.resolve_current(cover._close_relay, holder=holder)

    def reload_covers(self) -> None:
        """Reload cover configuration from file.

        This updates cover timings and creates new covers if needed.
        After reload, broadcasts all cover states to WebSocket clients.

        Raises:
            ReloadFailed: Some covers could not be set up, or a cover group is
                left with none. Raised at the end: the others are reloaded,
                and one that was there stays unless its platform changed.
        """
        _LOGGER.info("Reloading cover configuration")
        errors: list[str] = []
        self._configure_covers(reload_config=True, errors=errors)
        without = self.refresh_cover_groups()
        facade_sun = getattr(self._manager, "facade_sun", None)
        if facade_sun is not None:
            facade_sun.publish_discovery()

        # Broadcast updated states to WebSocket clients
        self._broadcast_all_states()
        raise_failed({("cover", "cover"): errors, ("cover_group", "group_members"): without})

    async def handle_cover_action(self, cover_id: str, action: str, extra_data: dict[str, Any] | None = None) -> None:
        """Handle cover action.

        Args:
            cover_id: Cover identifier
            action: Action to execute (open, close, stop, set_position)
            extra_data: Optional extra data (e.g., position value)
        """
        cover = self._covers.get(cover_id)
        if not cover:
            _LOGGER.warning("Cover %s not found for action", cover_id)
            return

        action_to_execute = cover_actions.get(action)
        if not action_to_execute:
            _LOGGER.warning("Unknown cover action: %s", action)
            return

        try:
            _f = getattr(cover, action_to_execute)
            # Filter extra_data to only pass params accepted by the action
            filtered = filter_cover_extra_data(action_to_execute, extra_data or {})
            if filtered:
                await _f(**filtered)
            else:
                await _f()
        except Exception as err:
            _LOGGER.error("Error executing cover action %s on %s: %s", action, cover_id, err)

    def handle_cover_command(self, device_id: str, command: str, message: str) -> None:
        """Handle MQTT cover command.

        Args:
            device_id: Cover identifier
            command: Command type ('set')
            message: Command payload
        """
        cover = self._covers.get(device_id)
        if not cover:
            return

        if command == "set":
            action_from_msg = cover_actions.get(message.upper())
            if action_from_msg:
                _f = getattr(cover, action_from_msg)
                self._manager.loop.create_task(_f())
            else:
                _LOGGER.debug("Unknown cover action %s for device %s", message, device_id)

    def _broadcast_all_states(self) -> None:
        """Broadcast current state of all covers via WebSocket.

        This is called after reload to ensure frontend receives
        the state of all covers, including newly created ones. Nothing caused it.
        """
        with caused(None):
            for cover in self._covers.values():
                try:
                    cover.send_state(cover.state, cover.json_position)
                except Exception as e:
                    _LOGGER.debug("Error broadcasting cover state %s: %s", cover.id, e)
            self._broadcast_group_states()

    def _broadcast_group_states(self) -> None:
        """Send every group's state, bypassing the change check of ``recompute``."""
        for group in self._groups.values():
            try:
                group.send_state(group.state, group.json_position)
            except Exception as e:
                _LOGGER.debug("Error broadcasting cover group state %s: %s", group.id, e)

    async def send_ha_autodiscovery(self) -> None:
        """Send Home Assistant autodiscovery for all covers."""
        for cover_id, cover in self._covers.items():
            self._announce_cover(cover_id, cover)
        for group_id, group in self._groups.items():
            self._announce_cover(group_id, group)

    def _announce_cover(self, cover_id: str, cover: Any) -> None:
        """Announce one cover as it is now; one hidden from HA to the native API only, a remote one not at all."""
        # A remote cover publishes nothing Home Assistant could read its state from.
        if getattr(cover, "is_remote", False) is True:
            return
        hidden = not cover.show_in_ha
        if hidden and self._manager._config_helper.native_api_enabled is not True:
            return
        is_group = cover.is_group is True if hasattr(cover, "is_group") else False
        # A group has tilt only while every member does
        has_tilt = cover.has_tilt if is_group else hasattr(cover, "tilt_position")
        msg_func = ha_cover_with_tilt_availabilty_message if has_tilt else ha_cover_availabilty_message
        extra = {}
        if is_group:
            prefix = self._manager._config_helper.topic_prefix.replace("/", "_")
            extra["member_unique_ids"] = [f"{prefix}_{COVER}{member}" for member in cover.members]
        payload = msg_func(
            id=cover_id,
            name=cover.name if hasattr(cover, "name") else cover_id,
            config_helper=self._manager._config_helper,
            device_class=cover.device_class,
            area=cover.area,
            **extra,
        )
        if is_group:
            # Unavailable with the controller, or when no member can be reached.
            topic = f"{self._manager._config_helper.topic_prefix}/{COVER}/{cover_id}/availability"
            payload["availability"] = [*payload["availability"], {"topic": topic}]
            payload["availability_mode"] = "all"
            cover.announced_own = self._only_own_members(cover)
            if not cover.announced_own:
                set_meta(payload, foreign_members=True)
        announce = self._manager.announce_hidden if hidden else self._manager.publish_ha_discovery
        announce(
            id=cover_id,
            ha_type=COVER,
            payload=payload,
        )

    async def move_to_area(self, cover_id: str, area: str | None) -> None:
        """Put one cover or cover group in ``area`` and announce it there, with its sun sensor if it has one.

        The live cover stays, a movement in progress included, and neither
        relay is touched. As a reload of the covers does, the old discovery
        is taken down and the new one sent at once. A group keeps its
        specification in step, so the reload that follows the save keeps it.
        """
        cover = self._covers.get(cover_id) or self._groups[cover_id]
        self._remove_cover_ha_discovery(cover_id)
        cover.area = area
        if cover_id in self._group_specs:
            members, name, _, device_class, show_in_ha = self._group_specs[cover_id]
            self._group_specs[cover_id] = (members, name, area, device_class, show_in_ha)
        self._announce_cover(cover_id, cover)
        if cover_id in self._groups:
            return
        facade_sun = getattr(self._manager, "facade_sun", None)
        if facade_sun is not None:
            facade_sun.announce_cover(cover)
