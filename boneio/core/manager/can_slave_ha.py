"""Home Assistant entities, on the master, for the outputs of a slave Black without a network.

A slave with its own network (``own_network``) has its own MQTT and shows its
outputs itself; one without has no way to Home Assistant but through the
master. Its outputs come from what it describes (see
``boneio.hardware.can.description``), under a device of its own in Home
Assistant, linked to the master's. Only a slave configured in
``remote_devices`` gets entities: an unknown one on the bus adds nothing.

Topics are the master's, apart from its own entities':
``<prefix>/can_output/<key>`` for state and ``<prefix>/cmd/can_output/<key>/set``
for commands, ``key`` being ``can_<device id>_<output id>`` - so an output
of the slave never meets one of the master's with the same id. An entity is
unavailable while the master is offline or the slave silent
(``<prefix>/can/<serial>/state``).
"""

from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING, Any

from boneio.const import CLOSED, CLOSING, COVER, LIGHT, OFF, ON, OPEN, OPENING, SWITCH, VALVE
from boneio.integration.homeassistant import (
    ha_cover_availabilty_message,
    ha_cover_with_tilt_availabilty_message,
    ha_led_availabilty_message,
    ha_light_availabilty_message,
    ha_switch_availabilty_message,
    ha_valve_availabilty_message,
    set_meta,
)

if TYPE_CHECKING:
    from boneio.core.manager import Manager
    from boneio.hardware.can.description import SlaveDescription

_LOGGER = logging.getLogger(__name__)

CAN_OUTPUT = "can_output"
CAN_COVER = "can_cover"

_OUTPUT_MESSAGES = {
    "switch": (SWITCH, ha_switch_availabilty_message),
    "light": (LIGHT, ha_light_availabilty_message),
    "valve": (VALVE, ha_valve_availabilty_message),
    "led": (LIGHT, ha_led_availabilty_message),
}


def _own_topics(payload: dict[str, Any], key: str) -> dict[str, Any]:
    """A cover message on the slave's topics: the master's own covers must not take its commands."""
    return {
        k: v.replace(f"/cmd/cover/{key}/", f"/cmd/{CAN_COVER}/{key}/").replace(f"/cover/{key}/", f"/{CAN_COVER}/{key}/")
        if isinstance(v, str) else v
        for k, v in payload.items()
    }


def slave_device(prefix: str, device: Any, serial: str, fw: str | None = None) -> dict[str, Any]:
    """The slave's own device in Home Assistant, linked to the master's (``prefix``)."""
    return {
        "identifiers": [f"{prefix}_can_{serial}"],
        "manufacturer": "boneIO",
        "model": "boneIO Black",
        "name": device.name,
        "serial_number": serial,
        "via_device": prefix,
        **({"sw_version": fw} if fw else {}),
    }


def entity_key(device_id: str, entity_id: str) -> str:
    """The id of a slave's entity on the master: a discovery object_id ([a-zA-Z0-9_-])."""
    return re.sub(r"[^a-zA-Z0-9_-]", "_", f"can_{device_id}_{entity_id}")


class CANSlaveEntities:
    """The Home Assistant entities of the slaves' outputs, on one master."""

    def __init__(self, manager: Manager) -> None:
        self._manager = manager
        # key -> (device id, kind, entity id on the slave)
        self.keys: dict[str, tuple[str, str, str]] = {}
        # device id -> (ha_type, key) published for it
        self._published: dict[str, set[tuple[str, str]]] = {}

    @property
    def _helper(self):
        return self._manager.config_helper

    def publish(self, device: Any, serial: str, description: SlaveDescription | None, fw: str | None) -> None:
        """Announce a configured slave's outputs; remove what it no longer has."""
        wanted: dict[tuple[str, str], dict[str, Any]] = {}
        if description is not None and not description.own_network and (
            self._helper.ha_discovery or self._helper.native_api_enabled
        ):
            for output in description.outputs:
                ha_type, message = _OUTPUT_MESSAGES.get(output.type, _OUTPUT_MESSAGES["switch"])
                key = entity_key(device.id, output.id)
                payload = message(id=key, name=output.name, config_helper=self._helper, device_type=CAN_OUTPUT)
                wanted[(ha_type, key)] = self._as_slaves(payload, device, serial, fw, output.name, output.id)
                self.keys[key] = (device.id, CAN_OUTPUT, output.id)
            for cover in description.covers:
                key = entity_key(device.id, cover.id)
                message = ha_cover_with_tilt_availabilty_message if cover.tilt else ha_cover_availabilty_message
                payload = _own_topics(
                    message(id=key, name=cover.name, device_class=cover.device_class, config_helper=self._helper),
                    key,
                )
                wanted[(COVER, key)] = self._as_slaves(payload, device, serial, fw, cover.name, cover.id)
                self.keys[key] = (device.id, CAN_COVER, cover.id)
        for ha_type, key in self._published.get(device.id, set()) - set(wanted):
            self._remove(ha_type, key)
        for (ha_type, key), payload in wanted.items():
            self._manager.publish_ha_discovery(id=key, ha_type=ha_type, payload=payload)
        self._published[device.id] = set(wanted)

    def forget(self, keep: set[str]) -> None:
        """Remove the entities of every slave not in ``keep`` (device ids) - gone from the config."""
        for device_id in set(self._published) - keep:
            for ha_type, key in self._published.pop(device_id):
                self._remove(ha_type, key)

    def output_state(self, device_id: str, output_id: str, on: bool, brightness: int | None = None) -> None:
        """An output's state; a dimmable one's brightness (0-255 from CAN) on the local LED's 0-65535."""
        key = entity_key(device_id, output_id)
        if self.keys.get(key) != (device_id, CAN_OUTPUT, output_id):
            return
        payload: dict[str, Any] = {"state": ON if on else OFF}
        if brightness is not None:
            payload["brightness"] = brightness * 257 if on else 0
        self._manager.send_message(
            topic=f"{self._helper.topic_prefix}/{CAN_OUTPUT}/{key}",
            payload=json.dumps(payload),
            retain=True,
        )

    def cover_state(self, device_id: str, cover_id: str, operation: int, position: int, tilt: int) -> None:
        """A slave's cover, as a local cover publishes itself: state, and position (and tilt) as JSON."""
        key = entity_key(device_id, cover_id)
        if self.keys.get(key) != (device_id, CAN_COVER, cover_id):
            return
        from boneio.hardware.can.client import COVER_CLOSING, COVER_OPENING, NO_TILT

        state = {COVER_OPENING: OPENING, COVER_CLOSING: CLOSING}.get(operation, CLOSED if position == 0 else OPEN)
        topic = f"{self._helper.topic_prefix}/{CAN_COVER}/{key}"
        self._manager.send_message(topic=f"{topic}/state", payload=state, retain=True)
        pos: dict[str, int] = {"position": position}
        if tilt != NO_TILT:
            pos["tilt"] = tilt
        self._manager.send_message(topic=f"{topic}/pos", payload=json.dumps(pos), retain=True)

    def _as_slaves(self, payload: dict[str, Any], device: Any, serial: str, fw: str | None,
                   name: str, config_id: str) -> dict[str, Any]:
        """Put an entity under the slave's own device, unavailable while the slave is silent.

        ``config_id`` is the output's or cover's id on the slave.
        """
        prefix = self._helper.topic_prefix
        payload = set_meta(dict(payload), source="can", config_id=config_id, parent=device.id)
        payload["device"] = slave_device(prefix, device, serial, fw)
        payload["name"] = name
        payload["availability"] = [{"topic": f"{prefix}/state"}, {"topic": f"{prefix}/can/{serial}/state"}]
        payload["availability_mode"] = "all"
        return payload

    def _remove(self, ha_type: str, key: str) -> None:
        topic = f"{self._helper.ha_discovery_prefix}/{ha_type}/{self._helper.serial_number}/{key}/config"
        self._manager.send_message(topic=topic, payload=None, retain=True)
        self._helper.remove_autodiscovery_msg(ha_type, topic)
        self.keys.pop(key, None)

