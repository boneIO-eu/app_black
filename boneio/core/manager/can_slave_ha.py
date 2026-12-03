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

from boneio.const import LIGHT, OFF, ON, SWITCH, VALVE
from boneio.integration.homeassistant import (
    ha_light_availabilty_message,
    ha_switch_availabilty_message,
    ha_valve_availabilty_message,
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
        if description is not None and not description.own_network and self._helper.ha_discovery:
            for output in description.outputs:
                ha_type, message = _OUTPUT_MESSAGES.get(output.type, _OUTPUT_MESSAGES["switch"])
                key = entity_key(device.id, output.id)
                payload = message(id=key, name=output.name, config_helper=self._helper, device_type=CAN_OUTPUT)
                wanted[(ha_type, key)] = self._as_slaves(payload, device, serial, fw, output.name)
                self.keys[key] = (device.id, CAN_OUTPUT, output.id)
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

    def output_state(self, device_id: str, output_id: str, on: bool) -> None:
        key = entity_key(device_id, output_id)
        if self.keys.get(key) != (device_id, CAN_OUTPUT, output_id):
            return
        self._manager.send_message(
            topic=f"{self._helper.topic_prefix}/{CAN_OUTPUT}/{key}",
            payload=json.dumps({"state": ON if on else OFF}),
            retain=True,
        )

    def _as_slaves(self, payload: dict[str, Any], device: Any, serial: str, fw: str | None,
                   name: str) -> dict[str, Any]:
        """Put an entity under the slave's own device, unavailable while the slave is silent."""
        prefix = self._helper.topic_prefix
        payload = dict(payload)
        payload["device"] = {
            "identifiers": [f"{prefix}_can_{serial}"],
            "manufacturer": "boneIO",
            "model": "boneIO Black",
            "name": device.name,
            "serial_number": serial,
            "via_device": prefix,
            **({"sw_version": fw} if fw else {}),
        }
        payload["name"] = name
        payload["availability"] = [{"topic": f"{prefix}/state"}, {"topic": f"{prefix}/can/{serial}/state"}]
        payload["availability_mode"] = "all"
        return payload

    def _remove(self, ha_type: str, key: str) -> None:
        topic = f"{self._helper.ha_discovery_prefix}/{ha_type}/{self._helper.serial_number}/{key}/config"
        self._manager.send_message(topic=topic, payload=None, retain=True)
        self._helper.remove_autodiscovery_msg(ha_type, topic)
        self.keys.pop(key, None)

