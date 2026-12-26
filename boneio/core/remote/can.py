"""CAN-based remote device implementation.

Supports controlling outputs and covers on remote boneIO devices via CANopen PDOs.
Each CANRemoteDevice wraps a BoneIOCANNode discovered on the CAN bus.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from boneio.const import DEFAULT_TILT_STEP
from boneio.core.remote.base import (
    RemoteDevice,
    RemoteDeviceProtocol,
    RemoteDeviceType,
)
from boneio.hardware.can.client import COVER_COMMANDS, NO_TILT, OUTPUT_TOGGLE

if TYPE_CHECKING:
    from boneio.core.manager.canopen import CANopenManager
    from boneio.core.messaging import MessageBus
    from boneio.hardware.can.description import SlaveDescription
    from boneio.hardware.can.node import BoneIOCANNode

_LOGGER = logging.getLogger(__name__)


def output_command(node: BoneIOCANNode, output_id: str, action: str) -> tuple[int, int] | None:
    """``(CAN index, state)`` for an output of a Black, by its id or its CAN number.

    The id is the slave's own (from its description); a number is the output's
    CAN index, as ``can_<node-id>`` actions give it. A toggle goes as a toggle
    to a Black of CAN revision 2 - it knows its output's state; an older one
    takes only on/off, so it gets the opposite of the state it last reported.
    """
    described = node.description.output(output_id) if node.description is not None else None
    if described is not None:
        index = described.index
    elif str(output_id).isdigit():
        index = int(output_id)
    else:
        _LOGGER.warning("Black %s has no output '%s'", node.serial or node.node_id, output_id)
        return None
    action = action.upper()
    if action == "TOGGLE":
        if (node.revision or 0) >= 2:
            return index, OUTPUT_TOGGLE
        return index, 0 if node.outputs.get(index) else 1
    if action in ("ON", "OFF"):
        return index, 1 if action == "ON" else 0
    _LOGGER.warning("Output action %s does not go over CAN (on, off, toggle)", action)
    return None


def cover_command(node: BoneIOCANNode, cover_id: str, action: str, **kwargs: Any) -> tuple[int, int, int] | None:
    """``(CAN index, command, value)`` for a cover of a slave Black, by its id or CAN number.

    The command is the action's place in COVER_COMMANDS; the value the
    position (SET_POSITION), tilt (TILT) or "open till" (SMART_TOGGLE).
    """
    described = node.description.cover(cover_id) if node.description is not None else None
    if described is not None:
        index = described.index
    elif str(cover_id).isdigit():
        index = int(cover_id)
    else:
        _LOGGER.warning("Black %s has no cover '%s'", node.serial or node.node_id, cover_id)
        return None
    action = action.upper()
    if action not in COVER_COMMANDS:
        _LOGGER.warning("Cover action %s does not go over CAN", action)
        return None
    step = kwargs.get("tilt_step") or DEFAULT_TILT_STEP
    value = {"SET_POSITION": kwargs.get("position"), "TILT": kwargs.get("tilt_position"),
             "SMART_TOGGLE": kwargs.get("always_open_till", 50),
             "TILT_STEP_OPEN": step, "TILT_STEP_CLOSE": step}.get(action, 0)
    if value is None:
        _LOGGER.warning("Cover action %s needs a value", action)
        return None
    return index, COVER_COMMANDS.index(action), max(0, min(100, int(value)))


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

        command = output_command(self._node, output_id, action)
        if command is None:
            return False
        output_index, state = command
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

        command = cover_command(self._node, cover_id, action, **kwargs)
        if command is None:
            return False
        return await self._canopen_manager.send_cover_command_to_node(self._node.node_id, *command)

    @property
    def outputs(self) -> list[dict[str, Any]]:
        """Get list of available outputs."""
        if self._node.configured_device:
            return []  # listed by the device it is configured as, not twice
        if self._node.description is not None:
            return [
                {"id": o.id, "name": o.name, "type": o.type, "interlock_groups": [],
                 "state": "ON" if self._node.outputs.get(o.index) else "OFF"}
                for o in self._node.description.outputs
            ]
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
        if self._node.configured_device or self._node.description is None:
            return []
        return [{"id": c.id, "name": c.name, "tilt": c.tilt} for c in self._node.description.covers]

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
        self._inputs: dict[str, tuple[Callable[[bool, bool], None], Callable[..., None]]] = {}
        self._modes: dict[str, str] = {}

    def register_input_callback(
        self,
        input_id: str,
        on_state: Callable[[bool, bool], None],
        on_event: Callable[..., None],
        mode: str = "event",
    ) -> None:
        """Take state changes ``on_state(value, publish_only)`` and click events ``on_event(code[, press])``."""
        self._inputs[input_id] = (on_state, on_event)
        self._modes[input_id] = mode

    @property
    def reachable(self) -> bool:
        return self.is_online

    def bind(self, node_id: int) -> None:
        self.node_id = node_id

    def set_online(self, online: bool) -> None:
        self.is_online = online
        self._note_reached(online)

    def feed_states(self, states: list[int], publish_only: bool) -> None:
        """States of inputs 1..n, in order."""
        for number, value in enumerate(states, start=1):
            self.feed_state(number, bool(value), publish_only)

    def feed_state(self, input_no: int, value: bool, publish_only: bool) -> None:
        callbacks = self._inputs.get(str(input_no))
        if callbacks is not None:
            callbacks[0](value, publish_only)

    def feed_event(self, input_no: int, code: int, press: int | None = None) -> None:
        """A click event of input ``input_no``; ``press`` numbers a hold that is reported more than once."""
        callbacks = self._inputs.get(str(input_no))
        if callbacks is not None:
            callbacks[1](code, *(() if press is None else (press,)))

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


class BlackDevice(CANInputDevice):
    """Another boneIO Black, a slave on this master's bus, known by its serial.

    Input numbers are the slave's IN numbers (``IN_05`` is 5). The slave
    detects clicks with its own settings and sends what its input is: click
    events for an event input, states for a binary sensor - an input here
    takes the same mode.

    Outputs and covers go by the slave's own ids, from its description: an
    action names ``salon / hall_light`` and keeps working when the slave's
    node-id or its output numbering changes. ``canopen`` and ``description``
    are set by the CANopen manager.
    """

    device_type = RemoteDeviceType.BONEIO_BLACK
    INPUTS = 64

    def __init__(self, id: str, name: str, serial: int) -> None:
        super().__init__(id=id, name=name, serial=serial)
        self.canopen: CANopenManager | None = None
        self.description: SlaveDescription | None = None
        # Remote covers on this slave: its cover states and whether it is on the bus.
        self._cover_callbacks: dict[str, Callable[[dict[str, Any]], None]] = {}
        self._availability_callbacks: dict[str, Callable[[bool], None]] = {}
        self._cover_states: dict[str, dict[str, Any]] = {}

    def register_cover_callback(self, cover_id: str, cb: Callable[[dict[str, Any]], None]) -> None:
        """``cb`` gets position and tilt as 0.0-1.0 and current_operation 0/1/2, as from ESPHome."""
        self._cover_callbacks[cover_id] = cb

    def unregister_cover_callback(self, cover_id: str) -> None:
        """A remote cover on this slave was removed: no states, no availability for it."""
        self._cover_callbacks.pop(cover_id, None)
        self._availability_callbacks.pop(cover_id, None)

    def register_availability_callback(self, cover_id: str, cb: Callable[[bool], None]) -> None:
        """``cb`` gets whether the slave is on the bus: now, and on every change."""
        self._availability_callbacks[cover_id] = cb
        cb(self.is_online)

    def set_online(self, online: bool) -> None:
        changed = online != self.is_online
        super().set_online(online)
        if changed:
            self.covers_described()

    def covers_described(self) -> None:
        """Have the remote covers look again at whether the slave is there and what their cover can do."""
        for cb in list(self._availability_callbacks.values()):
            cb(self.is_online)

    def feed_cover(self, cover_id: str, operation: int, position: int, tilt: int) -> None:
        """A cover state from the slave's TPDO: operation 0/1/2, position and tilt 0-100."""
        state = {"position": position / 100, "tilt": None if tilt == NO_TILT else tilt / 100,
                 "current_operation": operation}
        self._cover_states[cover_id] = state
        cb = self._cover_callbacks.get(cover_id)
        if cb is not None:
            cb(dict(state))

    def _node(self) -> BoneIOCANNode | None:
        if self.canopen is None or self.node_id is None:
            return None
        return self.canopen.nodes.get(self.node_id)

    async def control_output(self, output_id: str, action: str, message_bus: MessageBus | None = None) -> bool:
        node = self._node()
        if node is None or not self.is_online:
            _LOGGER.warning("Cannot switch %s on '%s': the Black is not on the bus", output_id, self.name)
            return False
        command = output_command(node, output_id, action)
        if command is None or self.canopen is None:
            return False
        return await self.canopen.send_command_to_node(target_node_id=node.node_id, output_index=command[0],
                                                       state=command[1])

    async def set_brightness(self, output_id: str, brightness: int) -> bool:
        """A dimmable output of the slave to ``brightness`` (0-255; 0 is off)."""
        node = self._node()
        if node is None or not self.is_online or self.canopen is None:
            _LOGGER.warning("Cannot dim %s on '%s': the Black is not on the bus", output_id, self.name)
            return False
        command = output_command(node, output_id, "ON" if brightness else "OFF")
        if command is None:
            return False
        sent = await self.canopen.send_command_to_node(target_node_id=node.node_id, output_index=command[0],
                                                       state=command[1], brightness=brightness)
        if sent and brightness:  # a step right after reads this, before the slave answers
            node.outputs[command[0]], node.brightness[command[0]] = 1, brightness
        return sent

    async def control_light(
        self, output_id: str, action: str, brightness: int | None = None, brightness_step: int | float | None = None
    ) -> bool:
        """An action of a light (as for ESPHome): on/toggle with a brightness, SET_BRIGHTNESS, steps.

        ``brightness`` is 0-255, ``brightness_step`` percent (10 by default).
        Steps start from the brightness the slave last reported. A slave
        dims only its LED outputs; another output just turns on.
        """
        action = action.upper()
        node = self._node()
        if node is None:
            return await self.control_output(output_id, action)
        command = output_command(node, output_id, "ON")
        if command is None:
            return False
        index = command[0]
        is_on = bool(node.outputs.get(index))
        current = node.brightness.get(index, 0) if is_on else 0
        step = round(255 * (brightness_step or 10) / 100)
        if action in ("ON", "TOGGLE") and brightness:
            if action == "TOGGLE" and is_on:
                return await self.control_output(output_id, "OFF")
            return await self.set_brightness(output_id, brightness)
        if action == "SET_BRIGHTNESS":
            if brightness is None:
                _LOGGER.error("SET_BRIGHTNESS needs a brightness")
                return False
            return await self.set_brightness(output_id, brightness)
        if action in ("BRIGHTNESS_UP", "BRIGHTNESS_UP_CYCLE"):
            wanted = current + step if current else step
            if wanted > 255:
                wanted = step if action == "BRIGHTNESS_UP_CYCLE" else 255
            return await self.set_brightness(output_id, wanted)
        if action in ("BRIGHTNESS_DOWN", "BRIGHTNESS_DOWN_CYCLE"):
            cycle = action == "BRIGHTNESS_DOWN_CYCLE"
            if not current:
                return await self.set_brightness(output_id, 255) if cycle else True
            if current <= step:
                return await (self.set_brightness(output_id, 255) if cycle else self.control_output(output_id, "OFF"))
            return await self.set_brightness(output_id, current - step)
        return await self.control_output(output_id, action)

    async def control_cover(
        self, cover_id: str, action: str, message_bus: MessageBus | None = None, **kwargs: Any
    ) -> bool:
        node = self._node()
        if node is None or not self.is_online or self.canopen is None:
            _LOGGER.warning("Cannot move %s on '%s': the Black is not on the bus", cover_id, self.name)
            return False
        command = cover_command(node, cover_id, action, **kwargs)
        if command is None:
            return False
        return await self.canopen.send_cover_command_to_node(node.node_id, *command)

    @property
    def outputs(self) -> list[dict[str, Any]]:
        """The slave's outputs, for actions and the panel."""
        if self.description is None:
            return []
        node = self._node()
        states = node.outputs if node is not None else {}
        return [
            {"id": o.id, "name": o.name, "type": o.type, "interlock_groups": [],
             **({"state": "ON" if states[o.index] else "OFF"} if o.index in states else {})}
            for o in self.description.outputs
        ]

    @property
    def covers(self) -> list[dict[str, Any]]:
        if self.description is None:
            return []
        return [{"id": c.id, "name": c.name, "tilt": c.tilt} for c in self.description.covers]

    def to_dict(self) -> dict[str, Any]:
        return {**super().to_dict(), "outputs": self.outputs, "covers": self.covers}
