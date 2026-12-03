"""CAN-based remote device implementation.

Supports controlling outputs and covers on remote boneIO devices via CANopen PDOs.
Each CANRemoteDevice wraps a BoneIOCANNode discovered on the CAN bus.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from boneio.core.remote.base import (
    RemoteDevice,
    RemoteDeviceProtocol,
    RemoteDeviceType,
)
from boneio.hardware.can.client import OUTPUT_TOGGLE

if TYPE_CHECKING:
    from boneio.core.manager.canopen import CANopenManager
    from boneio.core.messaging import MessageBus
    from boneio.hardware.can.node import BoneIOCANNode

_LOGGER = logging.getLogger(__name__)


class CANRemoteDevice(RemoteDevice):
    """CAN-based remote device.

    Controls outputs and covers on remote boneIO devices via CANopen PDO messages.
    Wraps a BoneIOCANNode discovered through heartbeat on the CAN bus.

    Args:
        node: The discovered BoneIOCANNode instance.
        canopen_manager: Reference to the CANopenManager for sending commands.
    """

    def __init__(
        self,
        node: BoneIOCANNode,
        canopen_manager: CANopenManager,
    ) -> None:
        """Initialize CAN remote device.

        Args:
            node: The discovered BoneIOCANNode instance.
            canopen_manager: Reference to CANopenManager for sending PDOs.
        """
        super().__init__(
            id=f"can_{node.node_id}",
            name=node.name,
            protocol=RemoteDeviceProtocol.CAN,
            device_type=RemoteDeviceType.BONEIO_BLACK,
            config={"node_id": node.node_id},
        )
        self._node = node
        self._canopen_manager = canopen_manager

        _LOGGER.info(
            "Configured CAN remote device '%s' (node_id=%d)",
            node.name,
            node.node_id,
        )

    @property
    def node(self) -> BoneIOCANNode:
        """Get the underlying CAN node."""
        return self._node

    @property
    def node_id(self) -> int:
        """Get the CANopen node ID."""
        return self._node.node_id

    @property
    def is_online(self) -> bool:
        """Check if the remote device is online."""
        return self._node.is_online and self._node.is_operational

    async def control_output(
        self,
        output_id: str,
        action: str,
        message_bus: MessageBus | None = None,
    ) -> bool:
        """Control an output on the remote device via CAN PDO.

        Args:
            output_id: ID/index of the output to control.
            action: Action to perform (ON, OFF, TOGGLE).
            message_bus: Not used for CAN (ignored).

        Returns:
            True if command was sent successfully.
        """
        if not self.is_online:
            _LOGGER.warning(
                "Cannot control output on offline CAN device '%s' (node_id=%d)",
                self._name,
                self._node.node_id,
            )
            return False

        try:
            output_index = int(output_id)
        except ValueError:
            _LOGGER.error(
                "Invalid output_id '%s' for CAN device (must be integer index)",
                output_id,
            )
            return False

        action = action.upper()
        if action == "TOGGLE":
            # The slave knows its output's state; an older one (CAN revision
            # 1) takes only on/off, so flip the state it last reported.
            if (self._node.revision or 0) >= 2:
                state = OUTPUT_TOGGLE
            else:
                state = 0 if self._node.outputs.get(output_index) else 1
        else:
            state = 1 if action == "ON" else 0

        _LOGGER.debug(
            "Sending CAN output command: device='%s', node_id=%d, output=%d, state=%d",
            self._name,
            self._node.node_id,
            output_index,
            state,
        )

        return await self._canopen_manager.send_command_to_node(
            target_node_id=self._node.node_id,
            output_index=output_index,
            state=state,
        )

    async def control_cover(
        self,
        cover_id: str,
        action: str,
        message_bus: MessageBus | None = None,
        **kwargs,
    ) -> bool:
        """Control a cover on the remote device via CAN PDO.

        Args:
            cover_id: ID of the cover to control.
            action: Action to perform (OPEN, CLOSE, STOP).
            message_bus: Not used for CAN (ignored).
            **kwargs: Additional parameters (position, tilt_position).

        Returns:
            True if command was sent successfully.
        """
        if not self.is_online:
            _LOGGER.warning(
                "Cannot control cover on offline CAN device '%s' (node_id=%d)",
                self._name,
                self._node.node_id,
            )
            return False

        # TODO: Implement cover control via CAN PDO (Faza 4)
        _LOGGER.warning(
            "Cover control via CAN not yet implemented (device='%s', cover='%s', action='%s')",
            self._name,
            cover_id,
            action,
        )
        return False

    @property
    def outputs(self) -> list[dict[str, Any]]:
        """Get list of available outputs."""
        result = []
        for out_idx, state_val in self._node.outputs.items():
            result.append(
                {
                    "id": str(out_idx),
                    "name": f"Output {out_idx}",
                    "state": "ON" if state_val else "OFF",
                    "type": "switch",  # Defaults to switch
                    "interlock_groups": [],
                }
            )
        return result

    @property
    def covers(self) -> list[dict[str, Any]]:
        """Get list of available covers."""
        # Not yet implemented
        return []

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary representation.

        Returns:
            Dictionary with device information.
        """
        data = super().to_dict()
        data["node_id"] = self._node.node_id
        data["is_online"] = self.is_online
        data["nmt_state"] = self._node.nmt_state.name
        data["serial"] = self._node.serial
        return data


class CANInputDevice(RemoteDevice):
    """Inputs of a device on the CAN bus, configured in ``remote_devices``.

    Made from config at start, before - or without - the device on the bus,
    so inputs can register against it. The CANopen manager binds it to the
    node-id the device answers on when it recognises the serial, and feeds it
    the device's frames.

    Args:
        id: Device id from config.
        name: Display name.
        serial: 0x1018:4 of the device.
    """

    device_type = RemoteDeviceType.GENERIC

    def __init__(self, id: str, name: str, serial: int) -> None:
        super().__init__(
            id=id,
            name=name,
            protocol=RemoteDeviceProtocol.CAN,
            device_type=self.device_type,
            config={"serial": f"{serial:08x}"},
        )
        self.serial = serial
        self.node_id: int | None = None
        self.is_online = False
        self._inputs: dict[str, tuple[Callable[[bool, bool], None], Callable[[int], None]]] = {}
        self._modes: dict[str, str] = {}

    def register_input_callback(
        self,
        input_id: str,
        on_state: Callable[[bool, bool], None],
        on_event: Callable[[int], None],
        mode: str = "event",
    ) -> None:
        """Take state changes ``on_state(value, publish_only)`` and click events ``on_event(code)``."""
        self._inputs[input_id] = (on_state, on_event)
        self._modes[input_id] = mode

    def bind(self, node_id: int) -> None:
        self.node_id = node_id

    def set_online(self, online: bool) -> None:
        self.is_online = online

    def feed_states(self, states: list[int], publish_only: bool) -> None:
        """States of inputs 1..n, in order."""
        for number, value in enumerate(states, start=1):
            self.feed_state(number, bool(value), publish_only)

    def feed_state(self, input_no: int, value: bool, publish_only: bool) -> None:
        callbacks = self._inputs.get(str(input_no))
        if callbacks is not None:
            callbacks[0](value, publish_only)

    def feed_event(self, input_no: int, code: int) -> None:
        """A click event of input ``input_no``."""
        callbacks = self._inputs.get(str(input_no))
        if callbacks is not None:
            callbacks[1](code)

    async def control_output(self, output_id: str, action: str, message_bus: MessageBus | None = None) -> bool:
        return False  # inputs only

    async def control_cover(
        self, cover_id: str, action: str, message_bus: MessageBus | None = None, **kwargs: Any
    ) -> bool:
        return False

    def to_dict(self) -> dict[str, Any]:
        return {**super().to_dict(), "serial": f"{self.serial:08x}", "node_id": self.node_id, "online": self.is_online}


class EdgeInput4Device(CANInputDevice):
    """A boneIO Edge Input 4 module: inputs 1-4, clicks detected by the module.

    ``mode`` of each input (event / binary_sensor) is what the module is told
    to send for it: click events too, or only the state.
    """

    device_type = RemoteDeviceType.EDGE_INPUT4
    INPUTS = 4

    def event_masks(self) -> dict[int, int]:
        """0x2100:n the configured inputs need: 0xFF button (events), 0x00 sensor (state only)."""
        return {int(n): 0xFF if mode == "event" else 0x00 for n, mode in self._modes.items()}


class BlackInputsDevice(CANInputDevice):
    """The inputs of another boneIO Black, a slave on this master's bus.

    Input numbers are the slave's IN numbers (``IN_05`` is 5). The slave
    detects clicks with its own settings and sends what its input is: click
    events for an event input, states for a binary sensor - an input here
    takes the same mode.
    """

    device_type = RemoteDeviceType.BONEIO_BLACK
    INPUTS = 64
