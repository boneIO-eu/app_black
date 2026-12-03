"""CAN → MQTT bridge for boneIO.

On a master with ``relay_to_mqtt``: publishes the output states a slave
without a network sends over CAN, under the master's topic prefix next to
the slave's availability (``<prefix>/can/<serial>/state``). Commands to a
slave go out from actions (CANRemoteDevice → RPDO), not from MQTT.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from boneio.core.manager import Manager
    from boneio.core.manager.canopen import CANopenManager
    from boneio.core.messaging import MessageBus

_LOGGER = logging.getLogger(__name__)


class CANMQTTBridge:
    """Publishes slaves' output states, received over CAN, to MQTT.

    Args:
        manager: Main boneIO manager.
        canopen_manager: CANopen manager instance.
        message_bus: MQTT message bus.
    """

    def __init__(
        self,
        manager: Manager,
        canopen_manager: CANopenManager,
        message_bus: MessageBus,
    ) -> None:
        """Initialize CAN-MQTT bridge.

        Args:
            manager: Main boneIO manager.
            canopen_manager: CANopen manager instance.
            message_bus: MQTT message bus.
        """
        self._manager = manager
        self._canopen = canopen_manager
        self._message_bus = message_bus
        self._running = False

        # Topic prefix for bridged slave devices
        self._topic_prefix = manager.config_helper.topic_prefix

    def start(self) -> None:
        """Start the bridge by registering callbacks."""
        if self._running:
            return

        self._running = True

        # Register CAN → MQTT: output state from slaves
        self._canopen.add_output_state_callback(self._on_can_output_state)

        _LOGGER.info("CAN-MQTT bridge started")

    def stop(self) -> None:
        """Stop the bridge."""
        self._running = False
        _LOGGER.info("CAN-MQTT bridge stopped")

    def _on_can_output_state(
        self, node_id: int, output_index: int, state: int
    ) -> None:
        """A slave's output state → ``<prefix>/can/<serial>/output/<n>``.

        By serial, as its availability: a node-id changes when the slave
        moves to another bus. A node not identified yet goes by node-id.
        """
        if not self._running:
            return

        node = self._canopen.get_node(node_id)
        device = node.serial if node and node.serial else f"node_{node_id}"
        topic = f"{self._topic_prefix}/can/{device}/output/{output_index}"
        payload = "ON" if state else "OFF"

        _LOGGER.debug(
            "CAN→MQTT: node=%d output=%d state=%s topic=%s",
            node_id, output_index, payload, topic,
        )

        try:
            self._message_bus.send_message(
                topic=topic, payload=payload, retain=True,
            )
        except Exception as e:
            _LOGGER.error("Failed to relay CAN state to MQTT: %s", e)

    def to_dict(self) -> dict[str, Any]:
        """Get bridge status as dictionary.

        Returns:
            Dictionary with bridge status.
        """
        return {
            "running": self._running,
            "mode": self._canopen._mode,
            "bridged_nodes": len(self._canopen.nodes),
        }
