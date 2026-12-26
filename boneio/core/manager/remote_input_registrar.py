"""Remote input registrar — registers remote inputs into InputManager.

This module handles the creation and lifecycle of remote input instances
(ESPHome binary sensors, future CAN/MQTT inputs) and registers them
into the shared ``InputManager._inputs`` dictionary.

Responsibilities:
- Parse ``remote_inputs`` config entries
- Create :class:`ESPHomeBinarySensorInput` instances
- Register device callbacks (e.g. ESPHome state subscriptions)
- Unregister (cleanup) all remote inputs before reload

.. note::
    The actual input dict (``_inputs``) lives in :class:`InputManager`.
    This helper only creates and destroys entries — it does not own the
    registry.  HA autodiscovery is delegated back to ``InputManager``
    via a callback.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

from boneio.components.input import (
    BoneioApiInput,
    CANInput,
    ESPHomeBinarySensorInput,
    MqttBinarySensorInput,
    RemoteInputBase,
    Zigbee2MQTTInput,
)
from boneio.components.input.threshold import ThresholdInput
from boneio.const import BINARY_SENSOR, EVENT_ENTITY, RELEASED
from boneio.core.remote.base import RemoteDeviceProtocol
from boneio.exceptions import NotApplied, Reason, goes_on, reason_of

if TYPE_CHECKING:
    from boneio.core.manager import Manager

_LOGGER = logging.getLogger(__name__)


class RemoteInputRegistrar:
    """Creates and manages remote input instances.

    This helper is owned by :class:`InputManager` and operates on
    the shared ``_inputs`` dictionary.  It is intentionally **not**
    a full manager — it delegates action parsing, event routing and
    state broadcasting to ``InputManager`` / ``Manager``.

    Args:
        manager: Top-level :class:`Manager` (used for action parsing).
        ha_discovery_fn: Callback to publish HA autodiscovery,
            signature: ``(ha_type, input_id, name, device_class, area,
            mqtt_sequences, enable_triple_click) -> None``.
    """

    def __init__(
        self,
        manager: Manager,
        ha_discovery_fn: Any = None,
    ) -> None:
        """Initialize registrar.

        Args:
            manager: Top-level Manager instance.
            ha_discovery_fn: Optional callable for HA discovery publishing.
        """
        self._manager = manager
        self._ha_discovery_fn = ha_discovery_fn
        # MQTT inputs that still need a subscription. Registration is
        # synchronous and subscribing is not, and the subscription has to be
        # remade after a broker restart anyway — so it is deferred to start().
        self._mqtt_inputs: list[MqttBinarySensorInput] = []
        # The MQTT inputs a reload replaced, by id, until their successors take their state over.
        self._previous: dict[str, MqttBinarySensorInput] = {}
        # (bridge, input_id, owner) of each Zigbee2MQTT input, to unregister on reload.
        self._zigbee_callbacks: list[tuple[Any, str, str]] = []
        # (device, sensor_id) of each ESPHome input, to unregister on reload.
        self._esphome_callbacks: list[tuple[Any, str]] = []
        # (device, input_id) -> the input of another boneIO Black, to unregister on reload.
        self._boneio_api_inputs: dict[tuple[Any, str], BoneioApiInput] = {}

    # ------------------------------------------------------------------
    # Registration
    # ------------------------------------------------------------------

    def register_all(
        self,
        inputs_dict: dict[str, Any],
        remote_device_manager: Any,
        remote_inputs_config: list[dict[str, Any]] | None = None,
        errors: list[str] | None = None,
    ) -> None:
        """Register remote inputs from the ``remote_inputs`` config section.

        Each entry in *remote_inputs_config* maps a binary sensor on a remote
        device to a local :class:`ESPHomeBinarySensorInput`.  The device is
        looked up via *remote_device_manager* by ``device_id``.

        Should be called **after** :meth:`RemoteDeviceManager.initialize` so
        that ESPHome devices and their connections are ready.

        Args:
            inputs_dict: Shared ``InputManager._inputs`` dictionary.
            remote_device_manager: Initialized :class:`RemoteDeviceManager`.
            remote_inputs_config: List of remote input dicts from
                ``config['remote_inputs']``.
            errors: Why an entry is not registered is added here. One whose
                device is configured but not there is registered with it.
        """
        for _ in self.register_steps(inputs_dict, remote_device_manager, remote_inputs_config, errors):
            pass

    def register_steps(
        self,
        inputs_dict: dict[str, Any],
        remote_device_manager: Any,
        remote_inputs_config: list[dict[str, Any]] | None,
        errors: list[str] | None = None,
    ) -> Iterator[None]:
        """Finish one input per step. A reload consumes all steps atomically."""
        count = 0
        for ri_cfg in remote_inputs_config or ():
            try:
                if self._register_single(inputs_dict, remote_device_manager, ri_cfg):
                    count += 1
            except Exception as err:  # noqa: BLE001 - one input, not all of them
                input_id = ri_cfg.get("id") or "_".join(filter(None, (ri_cfg.get("device_id"), ri_cfg.get("input_id"))))
                _LOGGER.error("Remote input '%s' skipped: %s", input_id, reason_of(err))
                if errors is not None:
                    errors.append(reason_of(err, f"remote input '{input_id}'"))
            yield
        # What a removed entry knew is not kept for a later reload.
        self._previous = {}

        if count:
            _LOGGER.info("Registered %d remote input(s)", count)

    async def start(self) -> None:
        """Subscribe every MQTT remote input to its topic.

        Called on each MQTT connect, not only the first: a broker restart drops
        subscriptions, and an input that silently stopped following its peer is
        the kind of fault nobody notices until the light does not come on.
        """
        for remote_input in self._mqtt_inputs:
            try:
                await self._manager.message_bus.subscribe_and_listen(
                    remote_input.topic, remote_input.on_mqtt_message, retain_aware=True
                )
                _LOGGER.debug(
                    "Remote input '%s' listening on %s",
                    remote_input.id,
                    remote_input.topic,
                )
            except Exception as err:  # noqa: BLE001 - one input, not all of them
                _LOGGER.error(
                    "Could not subscribe remote input '%s' to %s: %s",
                    remote_input.id,
                    remote_input.topic,
                    err,
                )

        if self._mqtt_inputs:
            _LOGGER.info(
                "Listening for %d remote input(s) over MQTT.", len(self._mqtt_inputs)
            )

    def _register_single(
        self,
        inputs_dict: dict[str, Any],
        remote_device_manager: Any,
        ri_cfg: dict[str, Any],
    ) -> bool:
        """Register a single remote input entry.

        Args:
            inputs_dict: Shared ``InputManager._inputs`` dictionary.
            remote_device_manager: Initialized :class:`RemoteDeviceManager`.
            ri_cfg: Single remote input config dict.

        Returns:
            True if registration succeeded, False when its device is not
            there or the entry is registered already.

        Raises:
            ValueError: The entry cannot work; the text says why.
        """
        device_id = ri_cfg.get("device_id")
        input_id = ri_cfg.get("input_id")
        remote_source = ri_cfg.get("remote_source", "esphome_api")

        if not device_id or not input_id:
            raise NotApplied("no device_id or input_id")

        # Build input ID: custom id or auto-generated
        custom_id = ri_cfg.get("id") or f"{device_id}_{input_id}"
        if (used := inputs_dict.get(custom_id)) is not None:
            if (getattr(used, "_device_id", None), getattr(used, "_sensor_id", None)) == (device_id, input_id):
                return False  # this very entry, registered by a reload meanwhile
            raise NotApplied("another input has this id")

        # Resolve device from remote device manager
        device = remote_device_manager.get_device(device_id)
        if not device:
            _LOGGER.warning(
                "Remote input '%s' references unknown device '%s', skipping",
                custom_id,
                device_id,
            )
            if why := self._manager.lacks_device(ri_cfg):
                raise NotApplied(why)
            return False

        name = ri_cfg.get("name") or custom_id
        mode = ri_cfg.get("mode", "binary_sensor")
        raw_actions = ri_cfg.get("actions", {})

        # Parse actions through Manager (resolves outputs, covers, etc.)
        parsed_actions = (
            self._manager.parse_actions(pin=custom_id, actions=raw_actions)
            if raw_actions
            else {}
        )

        common = {
            "id": custom_id,
            "name": name,
            "device_id": device_id,
            "sensor_id": input_id,
            "event_bus": self._manager._event_bus,
            "actions": parsed_actions,
            "mode": mode,
            "device_class": ri_cfg.get("device_class"),
            "area": ri_cfg.get("area"),
            "inverted": ri_cfg.get("inverted", False),
            "show_in_ha": ri_cfg.get("show_in_ha", False),
            "double_click_duration": ri_cfg.get("double_click_duration", 220),
            "long_press_duration": ri_cfg.get("long_press_duration", 400),
            "mqtt_sequences": ri_cfg.get("mqtt_sequences"),
            "sequence_mode": ri_cfg.get("sequence_mode", "exclusive"),
            "long_press_mqtt_mode": ri_cfg.get("long_press_mqtt_mode", "single"),
            "enable_triple_click": ri_cfg.get("enable_triple_click", False),
        }

        if remote_source == "mqtt":
            # Default to the topic a boneIO publishes its own inputs on
            # (boneio/<id>/input/<input>), so mirroring a peer needs no topic at
            # all; `topic` overrides it for anything that is not a boneIO.
            prefix = getattr(device, "topic_prefix", device_id)
            topic = ri_cfg.get("topic") or f"{prefix}/input/{input_id}"
            remote_input = MqttBinarySensorInput(
                topic=topic,
                value_key=ri_cfg.get("value_key"),
                payload_on=ri_cfg.get("payload_on"),
                payload_off=ri_cfg.get("payload_off"),
                **common,
            )
            previous = self._previous.pop(custom_id, None)
            if previous is not None:
                remote_input.take_over(previous)
            self._mqtt_inputs.append(remote_input)
        elif remote_source == "can":
            from boneio.core.manager.can_slave_ha import slave_device
            from boneio.core.remote.can import BlackDevice, CANInputDevice

            canopen = getattr(self._manager, "canopen", None)
            if canopen is None or not canopen.handles_modules:
                raise NotApplied("only a CAN master takes CAN inputs, and CAN is off or in slave mode")
            if not isinstance(device, CANInputDevice):
                raise NotApplied(f"its remote_source is 'can', but device '{device_id}' is not on CAN (protocol: can)")
            if not str(input_id).isdigit() or not 1 <= int(input_id) <= device.INPUTS:
                raise NotApplied(f"device '{device_id}' has inputs 1-{device.INPUTS}, not '{input_id}'")
            input_id = str(int(input_id))
            # The module detects clicks itself: none of the timing settings apply.
            for key in ("double_click_duration", "long_press_duration", "mqtt_sequences", "sequence_mode",
                        "long_press_mqtt_mode"):
                common.pop(key, None)
            prefix = self._manager.config_helper.topic_prefix
            remote_input = CANInput(
                availability_topic=f"{prefix}/can/{device.serial:08x}/state",
                ha_device=slave_device(prefix, device, f"{device.serial:08x}")
                if isinstance(device, BlackDevice) else None,
                **common,
            )
            device.register_input_callback(str(input_id), remote_input.on_state, remote_input.on_event, mode=mode)
        elif remote_source == "zigbee2mqtt":
            from boneio.core.remote.zigbee2mqtt import Zigbee2MQTTDevice

            if not isinstance(device, Zigbee2MQTTDevice):
                raise NotApplied(
                    f"its remote_source is 'zigbee2mqtt', but device '{device_id}' is not a "
                    "Zigbee2MQTT bridge (protocol: zigbee2mqtt)"
                )
            # The device need not be listed yet: the callback waits for it.
            remote_input = Zigbee2MQTTInput(**common)
            device.register_input_callback(input_id, remote_input.on_zigbee_state, owner=custom_id)
            self._zigbee_callbacks.append((device, input_id, custom_id))
        elif remote_source == "boneio_api":
            # By protocol, not by class: that would import the client library.
            if device.protocol is not RemoteDeviceProtocol.BONEIO_API:
                raise NotApplied(
                    f"its remote_source is 'boneio_api', but device '{device_id}' is not a boneIO Black "
                    "over its native API (protocol: boneio_api)"
                )
            if (used := self._boneio_api_inputs.get((device, input_id))) is not None:
                raise NotApplied(
                    f"input '{input_id}' of '{device_id}' is already used by '{used.id}'; put the actions there"
                )
            remote_input = BoneioApiInput(**common)
            self._boneio_api_inputs[(device, input_id)] = remote_input
            device.register_input_callback(
                input_id, remote_input.on_state, remote_input.on_event, remote_input.on_link
            )
        elif remote_source == "esphome_api":
            remote_input = ESPHomeBinarySensorInput(**common)
            if hasattr(device, "register_binary_sensor_callback"):
                device.register_binary_sensor_callback(
                    input_id, remote_input.on_remote_state_change
                )
                self._esphome_callbacks.append((device, input_id))
        else:
            # Refused rather than created: an input nothing ever updates would
            # appear in Home Assistant as an entity frozen at "released", which
            # looks like a wiring fault rather than a missing feature.
            raise NotApplied(
                f"its remote_source '{remote_source}' is not implemented. "
                "Use 'esphome_api', 'mqtt', 'can', 'zigbee2mqtt' or 'boneio_api'"
            )

        # Store as a regular input
        inputs_dict[custom_id] = remote_input

        # HA Autodiscovery — delegate to InputManager
        if ri_cfg.get("show_in_ha", False) and self._ha_discovery_fn:
            ha_type = EVENT_ENTITY if mode == "event" else "binary_sensor"
            extra = {}
            if remote_source == "can":
                # Unavailable in HA while the module is silent; no sequences on a module.
                extra = {"extra_availability_topic": remote_input.availability_topic,
                         "ha_device": remote_input.ha_device}
            self._ha_discovery_fn(
                ha_type=ha_type,
                input_id=custom_id,
                name=name,
                device_class=ri_cfg.get("device_class"),
                area=ri_cfg.get("area"),
                mqtt_sequences=None if remote_source == "can" else ri_cfg.get("mqtt_sequences"),
                enable_triple_click=ri_cfg.get("enable_triple_click", False),
                remote_device=device_id,
                remote_source=remote_source,
                **extra,
            )

        _LOGGER.info(
            "Registered remote input '%s' (source=%s, device=%s, sensor=%s, mode=%s)",
            custom_id,
            remote_source,
            device_id,
            input_id,
            mode,
        )
        return True

    def register_thresholds(
        self,
        inputs_dict: dict[str, Any],
        thresholds_config: list[dict[str, Any]] | None,
        errors: list[str] | None = None,
    ) -> None:
        """Register the ``threshold`` section's entries as inputs.

        Each threshold listens to its sensor on the EventBus under the listener
        id ``threshold_<id>``; :meth:`unregister_thresholds` removes exactly
        those. An id another input already has is skipped.

        Args:
            inputs_dict: Shared ``InputManager._inputs`` dictionary.
            thresholds_config: The section's entries.
            errors: What failed is added here and the other thresholds are
                registered; see ``goes_on``.
        """
        for cfg in thresholds_config or []:
            threshold_id = cfg.get("id", "")
            if threshold_id in inputs_dict:
                _LOGGER.warning("Threshold '%s': an input with this id already exists. Skipping.", threshold_id)
                if errors is not None:
                    errors.append(Reason(f"threshold '{threshold_id}': an input has this id"))
                continue
            try:
                self._register_threshold(inputs_dict, cfg)
            except Exception as err:
                if not goes_on(err, errors):
                    raise
                _LOGGER.exception("Could not set up threshold '%s'", threshold_id)
                errors.append(reason_of(err, f"threshold '{threshold_id}'"))

    def _register_threshold(self, inputs_dict: dict[str, Any], cfg: dict[str, Any]) -> None:
        """Register one entry of the ``threshold`` section."""
        event_bus = self._manager._event_bus
        threshold_id = cfg["id"]
        raw_actions = {k: v for k, v in (cfg.get("actions") or {}).items() if v}
        name = cfg.get("name") or threshold_id
        threshold = ThresholdInput(
            id=threshold_id,
            name=name,
            sensor_id=cfg["sensor_id"],
            above=cfg.get("above"),
            below=cfg.get("below"),
            hysteresis=cfg.get("hysteresis", 0),
            event_bus=event_bus,
            actions=self._manager.parse_actions(pin=threshold_id, actions=raw_actions) if raw_actions else {},
            device_class=cfg.get("device_class"),
            area=cfg.get("area"),
            show_in_ha=cfg.get("show_in_ha", False),
        )
        inputs_dict[threshold_id] = threshold
        event_bus.add_event_listener(
            event_type="sensor",
            entity_id=threshold.sensor_id,
            listener_id=f"threshold_{threshold_id}",
            target=threshold.on_sensor_event,
        )
        if threshold.show_in_ha and self._ha_discovery_fn:
            self._ha_discovery_fn(
                ha_type=BINARY_SENSOR,
                input_id=threshold_id,
                name=name,
                device_class=cfg.get("device_class"),
                area=cfg.get("area"),
            )
        _LOGGER.info("Registered threshold '%s' on sensor '%s'", threshold_id, threshold.sensor_id)

    def unregister_thresholds(self, inputs_dict: dict[str, Any]) -> None:
        """Remove every threshold from the inputs and stop its sensor listener."""
        event_bus = self._manager._event_bus
        for key in [k for k, v in inputs_dict.items() if isinstance(v, ThresholdInput)]:
            event_bus.remove_event_listener(listener_id=f"threshold_{key}")
            del inputs_dict[key]

    # ------------------------------------------------------------------
    # Unregistration
    # ------------------------------------------------------------------

    async def stop(self) -> None:
        """Unsubscribe every MQTT remote input.

        Without this a reload leaves the previous objects listening: the topic
        would still fire their callbacks, so one peer press would run both the
        old actions and the new ones.
        """
        for remote_input in self._mqtt_inputs:
            try:
                await self._manager.message_bus.unsubscribe_and_stop_listen(
                    remote_input.topic, remote_input.on_mqtt_message
                )
            except Exception as err:  # noqa: BLE001 - tearing down, keep going
                _LOGGER.debug(
                    "Could not unsubscribe remote input '%s': %s", remote_input.id, err
                )
        # A reload registers the entries again next; each new input takes over its predecessor's state.
        self._previous = {remote_input.id: remote_input for remote_input in self._mqtt_inputs}
        self._mqtt_inputs = []

    def unregister_all(self, inputs_dict: dict[str, Any]) -> None:
        """Remove all remote (virtual) input instances.

        Used during remote device reload to clean up before re-registering.
        Removes any input that is a :class:`RemoteInputBase` subclass, except
        thresholds, which have their own section and lifecycle.

        Args:
            inputs_dict: Shared ``InputManager._inputs`` dictionary.
        """
        # A removed entry must stop listening, and a kept one is registered anew.
        for device, input_id, owner in self._zigbee_callbacks:
            device.unregister_input_callback(input_id, owner)
        self._zigbee_callbacks = []
        for device, sensor_id in self._esphome_callbacks:
            device.unregister_binary_sensor_callback(sensor_id)
        self._esphome_callbacks = []
        for (device, input_id), remote_input in self._boneio_api_inputs.items():
            device.unregister_input_callback(input_id)
            if remote_input.is_active:
                # The release may come while nobody listens; what it would cancel must not run.
                self._manager.inputs._cancel_delayed_if_matching(remote_input, remote_input.id, RELEASED)
            # Here too: one with an id used twice is not among the inputs below.
            remote_input.abort()
        self._boneio_api_inputs = {}
        to_remove = [
            k for k, v in inputs_dict.items()
            if isinstance(v, RemoteInputBase) and not isinstance(v, ThresholdInput)
        ]
        for key in to_remove:
            # Its timers would press the input registered next under the same id,
            # which alone hears the release.
            inputs_dict.pop(key).let_go()
        if to_remove:
            _LOGGER.info("Unregistered %d remote input(s)", len(to_remove))
