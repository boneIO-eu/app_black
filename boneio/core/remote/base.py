"""Base classes for remote device support.

This module defines the abstract base class for all remote device implementations.
Each protocol (MQTT, CAN, Lox, ESPHome) will have its own implementation.
"""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from enum import Enum, StrEnum
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from boneio.core.messaging import MessageBus

_LOGGER = logging.getLogger(__name__)


class RemoteDeviceProtocol(StrEnum):
    """Supported remote device protocols."""
    
    MQTT = "mqtt"
    CAN = "can"
    LOX = "lox"
    ESPHOME_UDP = "esphome_udp"
    ESPHOME_API = "esphome_api"
    WLED = "wled"
    ZIGBEE2MQTT = "zigbee2mqtt"
    BONEIO_API = "boneio_api"


class RemoteDeviceType(StrEnum):
    """Supported remote device types."""
    
    BONEIO_BLACK = "boneio_black"
    ESPHOME = "esphome"
    LOX_SERVER = "lox_server"
    WLED = "wled"
    GENERIC = "generic"
    EDGE_INPUT4 = "edge_input4"
    ZIGBEE2MQTT = "zigbee2mqtt"


class RemoteDevice(ABC):
    """Abstract base class for remote devices.
    
    Remote devices represent external devices that can be controlled
    from this boneIO instance. Each protocol has its own implementation.
    
    Args:
        id: Unique identifier for this remote device
        name: Human-readable name
        protocol: Communication protocol
        device_type: Type of remote device
        config: Protocol-specific configuration
    """
    
    #: Whether what a command does to an output is reported before the command is answered.
    reports_before_answer: bool = False

    #: When the device stopped being reached, or was first tried in vain, by ``time.monotonic()``.
    lost_at: float | None = None

    def __init__(
        self,
        id: str,
        name: str,
        protocol: RemoteDeviceProtocol,
        device_type: RemoteDeviceType = RemoteDeviceType.GENERIC,
        config: dict[str, Any] | None = None,
    ) -> None:
        """Initialize remote device.
        
        Args:
            id: Unique identifier for this remote device
            name: Human-readable name
            protocol: Communication protocol
            device_type: Type of remote device
            config: Protocol-specific configuration
        """
        self._id = id
        self._name = name
        self._protocol = protocol
        self._device_type = device_type
        self._config = config or {}
        
        # Optional lists of known outputs/covers for UI dropdown
        self._outputs: list[dict[str, str]] = []
        self._covers: list[dict[str, str]] = []
        
        _LOGGER.debug(
            "Initialized remote device '%s' (protocol=%s, type=%s)",
            name, protocol.value, device_type.value
        )
    
    @property
    def id(self) -> str:
        """Get device ID."""
        return self._id
    
    @property
    def name(self) -> str:
        """Get device name."""
        return self._name
    
    @property
    def protocol(self) -> RemoteDeviceProtocol:
        """Get device protocol."""
        return self._protocol
    
    @property
    def device_type(self) -> RemoteDeviceType:
        """Get device type."""
        return self._device_type
    
    def _note_reached(self, reached: bool) -> None:
        """Keep since when the device is not reached."""
        if reached:
            self.lost_at = None
        elif self.lost_at is None:
            self.lost_at = time.monotonic()

    @property
    def reachable(self) -> bool | None:
        """Whether the device can be reached now; None when that is not known, or nobody has tried yet."""
        return None

    @property
    def outputs(self) -> list[dict[str, str]]:
        """Get list of known outputs (for UI dropdown)."""
        return self._outputs
    
    @property
    def covers(self) -> list[dict[str, str]]:
        """Get list of known covers (for UI dropdown)."""
        return self._covers
    
    def set_outputs(self, outputs: list[dict[str, Any]]) -> None:
        """Set list of known outputs.
        
        Args:
            outputs: List of output definitions with 'id', optional 'name'
                     and optional 'type' (switch/light/valve, from discovery)
        """
        self._outputs = [
            {"id": o["id"], "name": o.get("name", o["id"]), **({"type": o["type"]} if o.get("type") else {})}
            for o in outputs if o.get("id")
        ]
    
    def set_covers(self, covers: list[dict[str, Any]]) -> None:
        """Set list of known covers.
        
        Args:
            covers: List of cover definitions with 'id', optional 'name',
                    optional 'kind' (time/venetian), optional 'supports_tilt'
        """
        self._covers = []
        for c in covers:
            if not c.get("id"):
                continue
            cover_entry: dict[str, Any] = {
                "id": c["id"],
                "name": c.get("name", c["id"]),
            }
            # Preserve tilt support info from discovery
            if c.get("kind") is not None:
                cover_entry["kind"] = c["kind"]
            if c.get("supports_tilt") is not None:
                cover_entry["supports_tilt"] = c["supports_tilt"]
            elif c.get("kind") is not None:
                cover_entry["supports_tilt"] = c["kind"] == "venetian"
            self._covers.append(cover_entry)
    
    @abstractmethod
    async def control_output(
        self,
        output_id: str,
        action: str,
        message_bus: MessageBus | None = None,
    ) -> bool:
        """Control an output on the remote device.
        
        Args:
            output_id: ID of the output to control
            action: Action to perform (ON, OFF, TOGGLE)
            message_bus: Optional message bus for MQTT-based protocols
            
        Returns:
            True if command was sent successfully
        """
        pass
    
    @abstractmethod
    async def control_cover(
        self,
        cover_id: str,
        action: str,
        message_bus: MessageBus | None = None,
        **kwargs,
    ) -> bool:
        """Control a cover on the remote device.
        
        Args:
            cover_id: ID of the cover to control
            action: Action to perform (OPEN, CLOSE, STOP, TOGGLE, etc.)
            message_bus: Optional message bus for MQTT-based protocols
            **kwargs: Additional parameters (position, tilt_position)
            
        Returns:
            True if command was sent successfully
        """
        pass
    
    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary representation.
        
        Returns:
            Dictionary with device information
        """
        return {
            "id": self._id,
            "name": self._name,
            "protocol": self._protocol.value,
            "device_type": self._device_type.value,
            "outputs": self._outputs,
            "covers": self._covers,
        }
