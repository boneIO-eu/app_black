"""CANopen client for boneIO.

Provides async wrapper around canopen-asyncio library for communication
with other CANopen nodes on the CAN bus.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import queue
import time
from collections.abc import Callable
from types import ModuleType
from typing import TYPE_CHECKING

from boneio.hardware.can.node_id import UNCONFIGURED_NODE_ID

if TYPE_CHECKING:
    from can import BusABC

    try:
        from canopen import LocalNode, Network
    except ImportError:
        from canopen_asyncio import LocalNode, Network  # type: ignore[assignment]

try:
    import canopen

    CANOPEN_AVAILABLE = True
except ImportError:
    try:
        import canopen_asyncio as canopen  # type: ignore[no-redef]

        CANOPEN_AVAILABLE = True
    except ImportError as _import_err:
        CANOPEN_AVAILABLE = False
        canopen: ModuleType = None  # type: ignore[assignment]
        logging.getLogger(__name__).warning(
            "canopen module not available: %s. Install with: pip install canopen-asyncio",
            _import_err,
        )

_LOGGER = logging.getLogger(__name__)

# Default CAN interface settings
DEFAULT_INTERFACE = "socketcan"
DEFAULT_CHANNEL = "can0"
DEFAULT_BITRATE = 125000  # 125kbps - compatible with esphome-canopen

# Manufacturer-specific SDO objects of the local node (see _create_object_dictionary)
SDO_NODE_ID_INDEX = 0x2000
SDO_CONFIG_PAYLOAD_INDEX = 0x2001
SDO_CONFIG_TRIGGER_INDEX = 0x2002
# 0x2110:1-2: states of IN_01-IN_32 and IN_33-IN_64, bit 0 first. A master
# reads them when it recognises this Black, as it starts after the inputs did.
BLACK_INPUT_STATES = 0x2110
# CiA 301 abort code: data cannot be transferred or stored to the application
SDO_ABORT_CANNOT_STORE = 0x08000020

# 0x1018 identity of a Black: vendor 0 (no CiA vendor-ID yet), product "BLK1".
# Other nodes read it to tell a Black from an Edge Input 4 ("EIN4") or a
# device of someone else.
BLACK_PRODUCT_CODE = 0x424C4B31
# What a Black on CAN does (0x1018:3), raised when another Black has to
# match it: 2 - inputs sent to the master, outputs numbered by the board,
# toggle in output commands, the description (0x2120/0x2121, TPDO4), output
# states (0x2112) and covers (RPDO2, TPDO3, 0x2113).
BLACK_REVISION = 2

# 0x2112:1-2: output states by CAN index (bit 0 = index 0), for a master
# that starts after the slave: TPDO1 only comes on a change.
BLACK_OUTPUT_STATES = 0x2112
# 0x2114: [CAN index, brightness 0-255] of each LED output, read with them:
# TPDO1 carries a brightness only on a change.
BLACK_OUTPUT_BRIGHTNESS = 0x2114

# RPDO1 byte 1: what to do with the output. Toggle only from revision 2 on.
OUTPUT_OFF, OUTPUT_ON, OUTPUT_TOGGLE = 0, 1, 2

# Covers of a slave Black, by the CAN index of the open relay. RPDO2
# (0x300 + node): [cover, command, value, sender]; the command is the place
# of the cover action in this list, value the position, tilt or "open till".
# TPDO3 (0x380 + node): [cover, operation, position, tilt] - operation 0 idle,
# 1 opening, 2 closing; tilt 255 on a cover without one. The same 4 bytes
# per cover in 0x2113, for a master that starts after the slave.
COVER_COMMANDS = (
    "STOP", "OPEN", "CLOSE", "TOGGLE", "TOGGLE_OPEN", "TOGGLE_CLOSE", "SMART_TOGGLE",
    "SET_POSITION", "TILT", "TILT_OPEN", "TILT_CLOSE", "TILT_STEP_OPEN", "TILT_STEP_CLOSE",
)
COVER_IDLE, COVER_OPENING, COVER_CLOSING = 0, 1, 2
NO_TILT = 255
BLACK_COVER_STATES = 0x2113

# Heartbeat byte -> NMT state name, as the manager's callbacks take it.
HEARTBEAT_STATES = {
    0x00: "BOOT-UP",
    0x04: "STOPPED",
    0x05: "OPERATIONAL",
    0x7F: "PRE-OPERATIONAL",
}


class CANopenClient:
    """Async CANopen client for boneIO.

    Manages CANopen network connection and provides methods for
    sending/receiving data to/from other CANopen nodes.

    Args:
        channel: CAN interface name (e.g., 'can0', 'vcan0')
        bitrate: CAN bus bitrate in bps (default: 125000)
        node_id: Local node ID (1-127)
        interface: python-can interface (``socketcan``; ``virtual`` in tests)
        identity_serial: 0x1018:4 of this node
    """

    def __init__(
        self,
        channel: str = DEFAULT_CHANNEL,
        bitrate: int = DEFAULT_BITRATE,
        node_id: int = 1,
        interface: str = DEFAULT_INTERFACE,
        identity_serial: int = 0,
    ) -> None:
        """Initialize CANopen client.

        Args:
            channel: CAN interface name (e.g., 'can0', 'vcan0')
            bitrate: CAN bus bitrate in bps
            node_id: Local node ID (1-127)
        """
        if not CANOPEN_AVAILABLE:
            raise ImportError(
                "canopen-asyncio is not installed. "
                "Install it with: pip install canopen-asyncio"
            )

        self._channel = channel
        self._bitrate = bitrate
        self._node_id = node_id
        self._interface = interface
        self._identity_serial = identity_serial & 0xFFFFFFFF
        self._sdo_clients: dict[int, object] = {}
        self._network: Network | None = None
        self._local_node: LocalNode | None = None
        self._running = False
        self._loop: asyncio.AbstractEventLoop | None = None

        # Callbacks for received messages
        self._heartbeat_failures = 0
        self._heartbeat_report_at = 0.0
        self._heartbeat_callbacks: list[Callable[[int, str], None]] = []
        self._pdo_callbacks: list[Callable[[int, bytes], None]] = []
        #: Monotonic time the frame now given to the callbacks came from the bus, however long it waited for the loop.
        self.frame_at = 0.0

        # Callbacks for SDO commands (e.g. Node ID assignment, Config Reload)
        self._sdo_node_id_callback: Callable[[int], None] | None = None
        self._sdo_config_callback: Callable[[str], None] | None = None

    @property
    def is_connected(self) -> bool:
        """Check if connected to CAN bus."""
        return self._network is not None and self._running

    @property
    def node_id(self) -> int:
        """Get local node ID."""
        return self._node_id

    @property
    def network(self) -> Network | None:
        """The canopen network, for LSS; None while disconnected."""
        return self._network

    @property
    def channel(self) -> str:
        """Get CAN channel name."""
        return self._channel

    def _prepare_socketcan(self, network: Network) -> BusABC:
        """Prepare a private network off-loop. No notifier is active yet."""
        import can

        self._subscribe(network)
        return can.Bus(
            interface=self._interface, channel=self._channel, bitrate=self._bitrate, loop=self._loop,
        )

    async def connect(self) -> bool:
        """Connect to CAN bus and start CANopen network.

        Returns:
            True if connection successful, False otherwise.
        """
        if self._running:
            _LOGGER.warning("CANopen client already connected")
            return True

        network: Network | None = None
        try:
            self._loop = asyncio.get_running_loop()
            network = canopen.Network()
            if self._interface == "socketcan":
                # Backend imports, config files and opening the socket can
                # otherwise stall GPIO. Only connect() starts the notifier.
                opening = self._loop.run_in_executor(None, self._prepare_socketcan, network)
                try:
                    bus = await asyncio.shield(opening)
                except asyncio.CancelledError:
                    # Cancelling an asyncio waiter cannot stop a running worker.
                    opening.add_done_callback(self._discard_socket)
                    raise
                if self._running:
                    bus.shutdown()
                    return True
                network.bus = bus
            else:
                self._subscribe(network)

            self._network = network
            # Connect to CAN bus with asyncio loop
            network.connect(
                interface=self._interface,
                channel=self._channel,
                bitrate=self._bitrate,
                loop=self._loop,
            )

            # Create Object Dictionary and Local Node
            od = self._create_object_dictionary()
            self._local_node = canopen.LocalNode(self._node_id, od)
            network.add_node(self._local_node)
            self._setup_sdo_callbacks()

            self._running = True
            _LOGGER.info(
                "CANopen client connected to %s at %d bps, node_id=%d",
                self._channel,
                self._bitrate,
                self._node_id,
            )
            return True

        except Exception as e:
            _LOGGER.error("Failed to connect to CAN bus: %s", e)
            self._running = False
            if network is not None and network.bus is not None:
                with contextlib.suppress(Exception):
                    network.disconnect()
            self._network = None
            return False

    @staticmethod
    def _discard_socket(done: asyncio.Future[BusABC]) -> None:
        """Release a socket opened after its caller was cancelled."""
        if not done.cancelled() and done.exception() is None:
            done.result().shutdown()

    @property
    def receiving(self) -> bool:
        """False once python-can's receive thread has stopped on an error.

        It stops for good when the interface goes down under it (ENETDOWN):
        from then on nothing is received, and canopen raises that error on
        every send.
        """
        network = self._network
        if network is None:
            return True  # not connected: nothing to listen with
        notifier = network.notifier
        return network.bus is not None and notifier is not None and notifier.exception is None

    def reopen(self) -> bool:
        """A new bus and receive thread under the same network.

        The local node, its object dictionary (the states a master reads) and
        every subscription stay as they are.
        """
        network = self._network
        if network is None:
            return False
        notifier, bus = network.notifier, network.bus
        # Network.disconnect() would raise the stored error and keep the dead notifier.
        network.notifier = None
        network.bus = None
        if notifier is not None:
            with contextlib.suppress(Exception):
                notifier.stop(network.NOTIFIER_SHUTDOWN_TIMEOUT)
        if bus is not None:
            with contextlib.suppress(Exception):
                bus.shutdown()
        try:
            network.connect(interface=self._interface, channel=self._channel, bitrate=self._bitrate, loop=self._loop)
        except Exception as e:
            _LOGGER.warning("Could not reopen CAN bus %s: %s", self._channel, e)
            return False
        return True

    async def disconnect(self) -> None:
        """Disconnect from CAN bus."""
        if not self._running:
            return

        # Frames still in flight on the notifier thread are dropped from here.
        self._running = False
        network, self._network = self._network, None
        self._sdo_clients.clear()
        if network is not None:
            try:
                network.disconnect()
            except Exception as e:  # also the error that stopped receiving, raised again here
                _LOGGER.warning("Error disconnecting from CAN bus %s: %s", self._channel, e)
        _LOGGER.info("CANopen client disconnected from %s", self._channel)

    async def send_heartbeat(self, state: int = 0x05) -> bool:
        """Send heartbeat message.

        Args:
            state: NMT state (0x00=boot, 0x04=stopped, 0x05=operational, 0x7F=pre-op)

        Returns:
            True if sent successfully.
        """
        return self.send_heartbeat_now(state)

    def send_heartbeat_now(self, state: int) -> bool:
        """One frame, using the network's thread-safe send_message path."""
        network = self._network
        if not self.is_connected or network is None:
            _LOGGER.warning("Cannot send heartbeat: not connected")
            return False

        try:
            # Heartbeat COB-ID: 0x700 + node_id
            cob_id = 0x700 + self._node_id
            data = bytes([state])

            # Send raw CAN message
            network.send_message(cob_id, data)
            if self._heartbeat_failures:
                _LOGGER.info("CAN heartbeat resumed after %d failed sends", self._heartbeat_failures)
                self._heartbeat_failures = 0
            _LOGGER.debug(
                "Sent heartbeat: node_id=%d, state=0x%02X", self._node_id, state
            )
            return True

        except Exception as e:
            self._heartbeat_failures += 1
            now = time.monotonic()
            if self._heartbeat_failures == 1 or now >= self._heartbeat_report_at:
                _LOGGER.error("Failed to send heartbeat: %s (%d consecutive failures)", e, self._heartbeat_failures)
                self._heartbeat_report_at = now + 60
            return False

    async def send_pdo(
        self,
        pdo_number: int,
        data: bytes,
    ) -> bool:
        """Send PDO (Process Data Object) message.

        Args:
            pdo_number: PDO number (1-4 for TPDO)
            data: PDO data (up to 8 bytes)

        Returns:
            True if sent successfully.
        """
        network = self._network
        if not self.is_connected or network is None:
            _LOGGER.warning("Cannot send PDO: not connected")
            return False

        if pdo_number < 1 or pdo_number > 4:
            _LOGGER.error("Invalid PDO number: %d (must be 1-4)", pdo_number)
            return False

        if len(data) > 8:
            _LOGGER.error("PDO data too long: %d bytes (max 8)", len(data))
            return False

        try:
            # TPDO COB-IDs: TPDO1=0x180+node_id, TPDO2=0x280+node_id, etc.
            base_cob_ids = {1: 0x180, 2: 0x280, 3: 0x380, 4: 0x480}
            cob_id = base_cob_ids[pdo_number] + self._node_id

            network.send_message(cob_id, data)
            _LOGGER.debug(
                "Sent TPDO%d: node_id=%d, cob_id=0x%03X, data=%s",
                pdo_number,
                self._node_id,
                cob_id,
                data.hex(),
            )
            return True

        except Exception as e:
            _LOGGER.error("Failed to send PDO: %s", e)
            return False

    async def send_output_state(
        self,
        output_index: int,
        state: int,
        brightness: int = 0,
    ) -> bool:
        """Send output state via TPDO1.

        This is a convenience method for sending output state changes
        to other boneIO devices on the CAN bus.

        Args:
            output_index: Output index (0-47)
            state: State (0=OFF, 1=ON)
            brightness: Brightness level (0-255, for dimmers)

        Returns:
            True if sent successfully.
        """
        # Pack data: [output_index, state, brightness, reserved...]
        data = bytes(
            [
                output_index & 0xFF,
                state & 0x01,
                brightness & 0xFF,
                0,
                0,
                0,
                0,
                0,  # Reserved
            ]
        )

        return await self.send_pdo(1, data)

    async def send_command_to_node(
        self,
        target_node_id: int,
        output_index: int,
        state: int,
        brightness: int = 0,
    ) -> bool:
        """Send output command to a specific node via RPDO1.

        Uses COB-ID 0x200 + target_node_id (RPDO1) to address
        a specific slave device on the CAN bus.

        Args:
            target_node_id: Node ID of the target device (1-127).
            output_index: Output index on the target device (0-47).
            state: OUTPUT_OFF, OUTPUT_ON or OUTPUT_TOGGLE.
            brightness: Brightness level (0-255, for dimmers).

        Returns:
            True if sent successfully.
        """
        network = self._network
        if not self.is_connected or network is None:
            _LOGGER.warning("Cannot send command: not connected")
            return False

        try:
            # RPDO1 COB-ID: 0x200 + target_node_id
            cob_id = 0x200 + target_node_id
            data = bytes(
                [
                    output_index & 0xFF,
                    state & 0x03,
                    brightness & 0xFF,
                    self._node_id & 0xFF,  # sender node_id for traceability
                    0,
                    0,
                    0,
                    0,  # Reserved
                ]
            )

            network.send_message(cob_id, data)
            _LOGGER.debug(
                "Sent command to node %d: RPDO1 cob_id=0x%03X, output=%d, state=%d",
                target_node_id,
                cob_id,
                output_index,
                state,
            )
            return True

        except Exception as e:
            _LOGGER.error("Failed to send command to node %d: %s", target_node_id, e)
            return False

    def add_sdo_node_id_callback(self, callback: Callable[[int], None]) -> None:
        """Add callback for Node ID reassignment via SDO."""
        self._sdo_node_id_callback = callback

    def add_sdo_config_callback(self, callback: Callable[[str], None]) -> None:
        """Add callback for Config payload push via SDO."""
        self._sdo_config_callback = callback

    def _subscribe(self, network: Network) -> None:
        """Listen for heartbeats, TPDO1-4 of every node, RPDO1/2 to us and LSS requests."""
        cob_ids = [
            *range(0x701, 0x780),
            *range(0x181, 0x200),
            *range(0x281, 0x300),
            *range(0x381, 0x400),  # TPDO3: a slave's cover
            *range(0x481, 0x500),  # TPDO4: a slave's description changed
            0x200 + self._node_id,
            0x300 + self._node_id,  # RPDO2: a cover command to us
            0x7E5,  # LSS master: another one on the bus, as ours never comes back
        ]
        # Our own frames never come back on this socket, so a heartbeat on our
        # own node-id is another node using it: the collision check needs it.
        for cob_id in cob_ids:
            if cob_id in (0x180 + self._node_id, 0x280 + self._node_id, 0x380 + self._node_id,
                          0x480 + self._node_id):
                continue
            network.subscribe(cob_id, self._on_frame)

    def _on_frame(self, can_id: int, data: bytearray, timestamp: float) -> None:
        """Hand a received frame to the event loop.

        Called on python-can's notifier thread, so nothing is done here but
        the hand-over: callbacks run on the loop like the rest of boneIO.
        """
        loop = self._loop
        if not self._running or loop is None:
            return
        # RuntimeError: the loop closed between the check and the call.
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(self._dispatch, can_id, bytes(data), time.monotonic())

    def _dispatch(self, can_id: int, data: bytes, at: float) -> None:
        """Route one frame to the heartbeat or PDO callbacks (on the loop)."""
        if not self._running:
            return
        self.frame_at = at
        if 0x701 <= can_id <= 0x77F:
            if not data:
                return
            state = HEARTBEAT_STATES.get(data[0])
            if state is None:
                _LOGGER.debug("Unknown heartbeat state 0x%02X from node %d", data[0], can_id - 0x700)
                return
            self._on_heartbeat(can_id - 0x700, state)
            return
        for callback in self._pdo_callbacks:
            try:
                callback(can_id, data)
            except Exception as e:
                _LOGGER.error("Error in PDO callback: %s", e)

    async def sdo_upload(self, node_id: int, index: int, subindex: int, timeout: float = 1.0) -> bytes:
        """Read one object of another node (expedited or segmented SDO).

        Raises:
            canopen.SdoAbortedError: The node answered with an abort.
            TimeoutError: No answer within ``timeout``.
        """
        network = self._network
        if not self.is_connected or network is None:
            raise ConnectionError("CAN is not connected")
        sdo = self._sdo_client(network, node_id, timeout)
        try:
            return await asyncio.to_thread(sdo.upload, index, subindex)
        except canopen.SdoAbortedError:
            raise
        except canopen.SdoCommunicationError as err:
            raise TimeoutError(f"No SDO answer from node {node_id}: {err}") from err

    async def sdo_download(self, node_id: int, index: int, subindex: int, data: bytes, timeout: float = 1.0) -> None:
        """Write one object of another node (expedited for up to 4 bytes).

        Raises:
            canopen.SdoAbortedError: The node refused it.
            TimeoutError: No answer within ``timeout``.
        """
        network = self._network
        if not self.is_connected or network is None:
            raise ConnectionError("CAN is not connected")
        sdo = self._sdo_client(network, node_id, timeout)
        try:
            await asyncio.to_thread(sdo.download, index, subindex, data)
        except canopen.SdoAbortedError:
            raise
        except canopen.SdoCommunicationError as err:
            raise TimeoutError(f"No SDO answer from node {node_id}: {err}") from err

    def discard_sdo_responses(self) -> None:
        """Drop answers no request waits for (a node answering a raw SDO sweep).

        Left in a client's queue they would greet its next request with a
        warning.
        """
        for sdo in self._sdo_clients.values():
            sdo.responses = queue.Queue()

    def _sdo_client(self, network: Network, node_id: int, timeout: float):
        sdo = self._sdo_clients.get(node_id)
        if sdo is None:
            # A bare SDO client, not a RemoteNode: the node-id may be our own
            # (the collision check asks who else answers on it), and the
            # network already holds our LocalNode under that number.
            sdo = canopen.sdo.SdoClient(0x600 + node_id, 0x580 + node_id, canopen.ObjectDictionary())
            sdo.network = network
            network.subscribe(0x580 + node_id, sdo.on_response)
            self._sdo_clients[node_id] = sdo
        sdo.RESPONSE_TIMEOUT = timeout
        return sdo

    def _create_object_dictionary(self):
        """Create minimal Object Dictionary for SDO operations."""
        # Use module-level canopen (may be aliased from canopen_asyncio)
        ObjectDictionary = canopen.objectdictionary.ObjectDictionary
        Variable = canopen.objectdictionary.Variable
        Record = canopen.objectdictionary.Record

        od = ObjectDictionary()

        # 0x1018: identity, read-only
        identity = Record("Identity", 0x1018)
        for sub, (name, value) in enumerate(
            (
                ("Vendor-ID", 0),
                ("Product code", BLACK_PRODUCT_CODE),
                ("Revision number", BLACK_REVISION),
                ("Serial number", self._identity_serial),
            ),
            start=1,
        ):
            var = Variable(name, 0x1018, sub)
            var.data_type = 7  # UNSIGNED32
            var.access_type = "ro"
            var.default = value
            identity.add_member(var)
        od.add_object(identity)

        # 0x100A: manufacturer software version - the boneIO version.
        from boneio.version import __version__

        software = Variable("Manufacturer software version", 0x100A, 0)
        software.data_type = 9  # VISIBLE_STRING
        software.access_type = "const"
        software.default = __version__
        od.add_object(software)

        # 0x2000: Set Node ID
        var_node = Variable("Set Node ID", 0x2000, 0)
        var_node.data_type = 5  # uint8
        var_node.access_type = "rw"
        od.add_object(var_node)

        # 0x2001: Configuration Payload
        var_config = Variable("Configuration Payload", 0x2001, 0)
        var_config.data_type = 9  # VISIBLE_STRING (supports block transfer)
        var_config.access_type = "rw"
        od.add_object(var_config)

        # 0x2002: Trigger Configuration Update
        var_trigger = Variable("Trigger Config Update", 0x2002, 0)
        var_trigger.data_type = 5  # uint8
        var_trigger.access_type = "rw"
        od.add_object(var_trigger)

        from boneio.hardware.can.description import DESCRIPTION, DESCRIPTION_CRC

        # What this Black has, for a master (see description.py): UTF-8 JSON,
        # so DOMAIN - a VISIBLE_STRING is ASCII.
        description = Variable("IO description", DESCRIPTION, 0)
        description.data_type = 15  # DOMAIN
        description.access_type = "ro"
        od.add_object(description)
        description_crc = Variable("IO description CRC", DESCRIPTION_CRC, 0)
        description_crc.data_type = 7  # UNSIGNED32
        description_crc.access_type = "ro"
        description_crc.default = 0
        od.add_object(description_crc)

        outputs = Record("Output states", BLACK_OUTPUT_STATES)
        for sub in (1, 2):
            var = Variable(f"Outputs {32 * sub - 32}-{32 * sub - 1}", BLACK_OUTPUT_STATES, sub)
            var.data_type = 7  # UNSIGNED32
            var.access_type = "ro"
            var.default = 0
            outputs.add_member(var)
        od.add_object(outputs)

        brightness = Variable("Output brightness", BLACK_OUTPUT_BRIGHTNESS, 0)
        brightness.data_type = 15  # DOMAIN: 2 bytes per LED output
        brightness.access_type = "ro"
        od.add_object(brightness)

        covers = Variable("Cover states", BLACK_COVER_STATES, 0)
        covers.data_type = 15  # DOMAIN: 4 bytes per cover
        covers.access_type = "ro"
        od.add_object(covers)

        states = Record("Input states", BLACK_INPUT_STATES)
        for sub in (1, 2):
            var = Variable(f"IN_{32 * sub - 31:02d}-IN_{32 * sub:02d}", BLACK_INPUT_STATES, sub)
            var.data_type = 7  # UNSIGNED32
            var.access_type = "ro"
            var.default = 0
            states.add_member(var)
        od.add_object(states)

        return od

    def set_description(self, raw: bytes, crc: int) -> None:
        """What this Black has, for a master to read (0x2120, its CRC in 0x2121)."""
        if self._local_node is None:
            return
        from boneio.hardware.can.description import DESCRIPTION, DESCRIPTION_CRC

        self._local_node.set_data(DESCRIPTION, 0, raw)
        self._local_node.set_data(DESCRIPTION_CRC, 0, crc.to_bytes(4, "little"))

    def set_cover_states(self, raw: bytes) -> None:
        """This Black's covers, 4 bytes each as in TPDO3, for a master to read (0x2113)."""
        if self._local_node is None:
            return
        self._local_node.set_data(BLACK_COVER_STATES, 0, raw)

    async def send_cover_command(self, target_node_id: int, cover_index: int, command: int, value: int) -> bool:
        """Tell a slave's cover what to do (RPDO2, see COVER_COMMANDS)."""
        network = self._network
        if not self.is_connected or network is None:
            _LOGGER.warning("Cannot send cover command: not connected")
            return False
        try:
            network.send_message(
                0x300 + target_node_id,
                bytes([cover_index & 0xFF, command & 0xFF, value & 0xFF, self._node_id & 0xFF, 0, 0, 0, 0]),
            )
            return True
        except Exception as e:
            _LOGGER.error("Failed to send cover command: %s", e)
            return False

    def set_output_states(self, states: int) -> None:
        """This Black's output states by CAN index, for a master to read (0x2112)."""
        if self._local_node is None:
            return
        for sub in (1, 2):
            word = (states >> (32 * (sub - 1))) & 0xFFFFFFFF
            self._local_node.set_data(BLACK_OUTPUT_STATES, sub, word.to_bytes(4, "little"))

    def set_output_brightness(self, raw: bytes) -> None:
        """This Black's LED outputs, [CAN index, brightness] each, for a master to read (0x2114)."""
        if self._local_node is None:
            return
        self._local_node.set_data(BLACK_OUTPUT_BRIGHTNESS, 0, raw)

    def set_input_states(self, states: int) -> None:
        """This Black's input states, bit 0 = IN_01, for a master to read (0x2110)."""
        if self._local_node is None:
            return
        for sub in (1, 2):
            word = (states >> (32 * (sub - 1))) & 0xFFFFFFFF
            self._local_node.set_data(BLACK_INPUT_STATES, sub, word.to_bytes(4, "little"))

    def _setup_sdo_callbacks(self) -> None:
        """Hook SDO writes to the LocalNode's object dictionary.

        canopen has no per-index SDO callback: ``LocalNode`` calls every write
        callback for every download, before the value is stored, and turns an
        ``SdoAbortedError`` raised there into an SDO abort for the sender.

        A node id write (0x2000) is taken only while this controller is still
        unconfigured (node id 127): that is how a master commissions a new
        slave. A configured controller refuses it, since any node on the bus
        could otherwise renumber it and nothing authenticates the sender.

        Configuration push (0x2001 payload, 0x2002 trigger) is refused. Any node
        on the bus could otherwise replace this controller's configuration, and
        nothing authenticates the sender yet — see
        .ai-plans/PLAN_can_config_signing.md. ``_sdo_config_callback`` stays
        registered for when signed payloads land.
        """
        if not self._local_node:
            return

        def _on_sdo_write(index: int, subindex: int, od, data: bytes) -> None:
            if index == SDO_NODE_ID_INDEX:
                if self._node_id != UNCONFIGURED_NODE_ID:
                    _LOGGER.warning(
                        "Refused node id change over CAN: this controller already has node id %d; change it in its own panel",
                        self._node_id,
                    )
                    raise canopen.SdoAbortedError(SDO_ABORT_CANNOT_STORE)
                if data and self._sdo_node_id_callback:
                    new_id = int.from_bytes(data, byteorder="little")
                    _LOGGER.info("SDO Write to Node ID: %d", new_id)
                    self._sdo_node_id_callback(new_id)
            elif index in (SDO_CONFIG_PAYLOAD_INDEX, SDO_CONFIG_TRIGGER_INDEX):
                _LOGGER.warning(
                    "Refused configuration push over CAN (SDO 0x%04X): unsigned configuration is not accepted",
                    index,
                )
                raise canopen.SdoAbortedError(SDO_ABORT_CANNOT_STORE)

        self._local_node.add_write_callback(_on_sdo_write)

    async def send_sdo_download(
        self, target_node_id: int, index: int, data: bytes
    ) -> bool:
        """Send SDO block download to a remote node.

        Args:
            target_node_id: Target CAN node ID.
            index: Object Dictionary index.
            data: Payload to send.

        Returns:
            True if sent successfully.
        """
        if not self.is_connected or self._network is None:
            _LOGGER.warning("Cannot send SDO: not connected")
            return False

        try:
            if target_node_id not in self._network:
                # Add a dummy RemoteNode to use its SDO client
                self._network.add_node(target_node_id, None)

            node = self._network[target_node_id]

            # SDO download can block waiting for CAN responses, so run in executor
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(None, node.sdo.download, index, 0, data)

            _LOGGER.debug(
                "SDO Download complete to node %d: index=0x%04X, bytes=%d",
                target_node_id,
                index,
                len(data),
            )
            return True

        except Exception as e:
            _LOGGER.error("Failed SDO download to node %d: %s", target_node_id, e)
            return False

    def add_heartbeat_callback(
        self,
        callback: Callable[[int, str], None],
    ) -> None:
        """Add callback for received heartbeat messages.

        Args:
            callback: Function(node_id, state) called on heartbeat reception.
        """
        self._heartbeat_callbacks.append(callback)

    def add_pdo_callback(
        self,
        callback: Callable[[int, bytes], None],
    ) -> None:
        """Add callback for received PDO messages.

        Args:
            callback: Function(cob_id, data) called on PDO reception.
        """
        self._pdo_callbacks.append(callback)

    def _on_heartbeat(self, node_id: int, state: str) -> None:
        """Handle received heartbeat message.

        Args:
            node_id: Node ID of sender
            state: NMT state string
        """
        _LOGGER.debug("Received heartbeat: node_id=%d, state=%s", node_id, state)
        for callback in self._heartbeat_callbacks:
            try:
                callback(node_id, state)
            except Exception as e:
                _LOGGER.error("Error in heartbeat callback: %s", e)

    async def __aenter__(self) -> CANopenClient:
        """Async context manager entry."""
        await self.connect()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        """Async context manager exit."""
        await self.disconnect()
