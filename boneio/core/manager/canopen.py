"""CANopen manager for boneIO.

Manages CANopen network communication between boneIO devices.
Handles node discovery, heartbeat monitoring, and PDO exchange.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import itertools
import logging
import os
import shutil
import sys
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from boneio.const import INPUT_SENSOR, LED, LONG
from boneio.core.atomic_file import write_atomically
from boneio.core.auth import client_permissions
from boneio.core.config.write_lock import CONFIG_WRITE_LOCK
from boneio.core.utils.util import split_cover_action
from boneio.hardware.can.client import (
    BLACK_COVER_STATES,
    BLACK_INPUT_STATES,
    BLACK_OUTPUT_BRIGHTNESS,
    BLACK_OUTPUT_STATES,
    BLACK_REVISION,
    CANOPEN_AVAILABLE,
    COVER_CLOSING,
    COVER_COMMANDS,
    COVER_IDLE,
    COVER_OPENING,
    NO_TILT,
    OUTPUT_TOGGLE,
    CANopenClient,
    canopen,
)
from boneio.hardware.can.description import (
    DESCRIPTION,
    DESCRIPTION_CRC,
    DescribedCover,
    DescribedInput,
    DescribedOutput,
    SlaveDescription,
)
from boneio.hardware.can.description import crc as description_crc
from boneio.hardware.can.lss import LssError, LssScanner
from boneio.hardware.can.node import (
    BLACK_PRODUCT,
    KNOWN_MODULES,
    BoneIOCANNode,
    NMTState,
    NodeKind,
    OutputStateMessage,
)

if TYPE_CHECKING:
    from boneio.core.manager import Manager
    from boneio.core.manager.can_slave_ha import CANSlaveEntities

_LOGGER = logging.getLogger(__name__)

# Heartbeat interval in seconds
HEARTBEAT_INTERVAL = 1.0

# Node timeout in seconds (consider offline if no heartbeat)
NODE_TIMEOUT = 5.0

# A bus nobody acknowledges (no other node, no termination) goes bus-off again
# seconds after every restart. Restarts back off from 2s up to this, and the
# count resets once the bus has stayed out of bus-off this long after one.
BUS_OFF_RESTART_MAX_DELAY = 300.0
BUS_OFF_HEALTHY_RESET = 60.0

# A node that does not answer the identity read is asked again after 2, 4, ...
# seconds, never less often than this.
CLASSIFY_RETRY_MAX_DELAY = 60.0

# Edge Input 4 objects read when a module is recognised: input 1-4 state.
EDGE_INPUT4_STATE_OBJECTS = (0x2011, 0x2021, 0x2031, 0x2041)
# 0x2100:1-4 click event mask of input 1-4; "save" to 0x1010:1 keeps it.
EDGE_INPUT4_EVENT_MASK = 0x2100
STORE_PARAMETERS = 0x1010
# CiA 305: an LSS master sends its requests here.
LSS_MASTER_COB_ID = 0x7E5

# A slave Black's input frame, TPDO2: input (IN number), code, sequence, flags.
# Codes 3-6 are the click events of an Edge Input 4; a binary sensor sends 0/1.
BLACK_INPUT_CODES = {"released": 0, "pressed": 1, "single": 3, "double": 4, "triple": 5, "long": 6}
BLACK_INPUT_PUBLISH_ONLY = 0x01

# On a "long": it reports a hold again that an earlier frame told of. A slave
# from before this never sets it, a master from before this does not look.
BLACK_INPUT_GOES_ON = 0x02

# A slave Black sends "long" for every report of a hold, one each LONG_REPORT
# seconds and one at the release (MultiClickDetector). The first report of the
# next hold comes its long_press_duration (0.4 s unless configured), the bounce
# time and the finger's way after that. Without the mark above, a report that
# comes within HOLD_GAP of the last is of the same hold: the limit is so long
# because a slave that is held up sends late, and a hold taken for two presses
# toggles a gate twice, while two taken for one run it once. Each frame lost
# in between adds LONG_REPORT, up to LOST_REPORTS in all: the count is of all
# the slave's inputs, and wrong after a restart nobody heard.
LONG_REPORT = 0.2
HOLD_GAP = 0.6
LOST_REPORTS = 2.0
# With the mark it is the same hold for as long as one can last, or, with a
# frame lost that may have been the first of another, for LOST_FIRST. After a
# report with it, one without is the first of another press, however soon.
LONGEST_HOLD = 30.0
LOST_FIRST = 3.0
# One count for all, so a press never has the number of one before a reload.
_presses = itertools.count(1)


def _input_number(boneio_input: str) -> int | None:
    """``in_05`` -> 5; None for an input that is not one of the IN terminals."""
    name = boneio_input.lower()
    if name.startswith("in_") and name[3:].isdigit() and 1 <= int(name[3:]) <= 64:
        return int(name[3:])
    return None

_STATE_MAP = {
    "BOOT-UP": NMTState.BOOT_UP,
    "STOPPED": NMTState.STOPPED,
    "OPERATIONAL": NMTState.OPERATIONAL,
    "PRE-OPERATIONAL": NMTState.PRE_OPERATIONAL,
}


def _store_sdo_config(config_path: str, config_str: str) -> bool:
    """Replace config.yaml with a payload pushed over CAN, if it would load.

    Anything on the bus can write this object, and whatever lands in
    config.yaml is what the controller boots from. So the payload goes
    through the same validation as a startup first — as a file in the config
    directory, so its ``!include`` and ``!secret`` resolve the way they will
    for real — and the file it replaces is kept beside it.

    Args:
        config_path: The controller's config.yaml.
        config_str: The pushed configuration.

    Returns:
        True if config.yaml now holds the payload, False if it was refused.
    """
    from boneio.core.config.yaml_util import load_config_from_file

    config_dir = os.path.dirname(config_path)
    fd, candidate = tempfile.mkstemp(dir=config_dir, prefix=".sdo-config.", suffix=".yaml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(config_str)
        # Outside the lock: validation takes seconds, and other saves would
        # wait for all of it.
        try:
            loaded = load_config_from_file(candidate)
        except Exception as err:
            _LOGGER.error("Rejected configuration pushed over CAN: %s", getattr(err, "reason", err))
            return False
        if not loaded:
            _LOGGER.error("Rejected configuration pushed over CAN: it is empty")
            return False
    finally:
        # The validation also leaves a cache next to the file it read.
        for leftover in (candidate, candidate + ".cache.pkl"):
            with contextlib.suppress(FileNotFoundError):
                os.unlink(leftover)

    backup = config_path + ".sdo.bak"
    with CONFIG_WRITE_LOCK:
        if os.path.exists(config_path):
            shutil.copy2(config_path, backup)
        write_atomically(config_path, config_str)
    _LOGGER.warning(
        "Replaced %s with a configuration pushed over CAN. The previous one "
        "is at %s.",
        config_path,
        backup,
    )
    return True


def _loop_location(loop_id: int) -> str:
    """Sample only on anomalies. Never include request data or local variables."""
    stack = []
    frame = sys._current_frames().get(loop_id)
    while frame is not None and len(stack) < 6:
        stack.append(f"{frame.f_code.co_name}:{frame.f_lineno}")
        frame = frame.f_back
    return " ".join(stack)


class CANopenManager:
    """Manager for CANopen communication between boneIO devices.

    Handles:
    - Connection to CAN bus
    - Periodic heartbeat transmission
    - Discovery and monitoring of other nodes
    - PDO exchange for output state synchronization

    Args:
        manager: Main boneIO manager instance
        config: CANopen configuration dictionary
    """

    # python-can interface of the client; tests run on "virtual".
    CLIENT_INTERFACE = "socketcan"
    # How long start() listens for another node on our own node-id.
    COLLISION_LISTEN_SECONDS = 3.0
    # How long start() waits for the CAN interface to appear, and how often it looks.
    INTERFACE_WAIT_SECONDS = 180.0
    INTERFACE_POLL_SECONDS = 1.0
    # While receiving has stopped, the interface is looked at this often.
    RECEIVE_RETRY_SECONDS = 5.0
    # SDO timeout of each read while recognising a node.
    CLASSIFY_SDO_TIMEOUT = 1.0
    # LSS: answer timeout (each 1 bit of a module's revision and serial costs
    # one), how often the master looks for modules waiting for a node-id, and
    # how long a sweep / a manual scan waits for answers and boot-ups.
    # A module answers in 1-5 ms, on a BeagleBone under load too (measured);
    # at 0.5 s a fastscan of serial a83c6b64 took 8.8 s, nearly all timeouts.
    LSS_RESPONSE_TIMEOUT = 0.1
    LSS_INTERVAL = 10.0
    SWEEP_LISTEN_SECONDS = 1.5
    SCAN_SETTLE_SECONDS = 3.0
    # A silent node still holds its node-id this long (it may be powered off).
    NODE_ID_HOLD_SECONDS = 300.0
    # After start, how long a configured module may stay unseen before it is
    # published offline (a sweep and an LSS round fit in it).
    MODULE_GRACE_SECONDS = 15.0
    # Another master's LSS scan: warned at most this often, and shown in
    # Diagnostics while one came within OTHER_MASTER_SHOWN_SECONDS.
    OTHER_MASTER_WARN_SECONDS = 600.0
    OTHER_MASTER_SHOWN_SECONDS = 60.0
    # Slave: how often the description is rebuilt to catch a reloaded
    # configuration (cheap: nothing goes on the bus unless it changed).
    DESCRIBE_SECONDS = 5.0

    def __init__(
        self,
        manager: Manager | None = None,
        config: dict[str, Any] | None = None,
    ) -> None:
        """Initialize CANopen manager.

        Args:
            manager: Main boneIO manager instance
            config: CANopen configuration with keys:
                - enabled: bool (default: False)
                - channel: str (default: 'can0')
                - bitrate: int (default: 125000)
                - node_id: int (default: 1)
        """
        self._manager = manager
        self._config = config or {}

        self._enabled = self._config.get("enabled", False)
        self._channel = self._config.get("channel", "can0")
        self._bitrate = self._config.get("bitrate", 125000)
        self._node_id: int | str = self._config.get("node_id", 1)
        self._mode = self._config.get("mode", "master")
        self._master_node_id: int | None = self._config.get("master_node_id")
        self._last_rpdo_warning = float("-inf")
        self._auto_setup = self._config.get("auto_setup", True)
        self._restart_on_error = self._config.get("restart_on_error", True)
        self._bus_off_restarts = 0
        self._last_bus_off_restart = 0.0
        self._next_bus_off_restart = 0.0
        self._next_receive_retry = 0.0
        self._receive_lost = False

        self._client: CANopenClient | None = None
        self._nodes: dict[int, BoneIOCANNode] = {}
        self._running = False

        self._heartbeat_task: asyncio.Task | None = None
        self._monitor_task: asyncio.Task | None = None
        self._background_tasks: set[asyncio.Task] = set()

        # Callbacks for external handlers
        self._output_state_callbacks: list[Callable[[int, int, int], None]] = []
        # Called with the node each time an Edge Input 4 module is recognised.
        self.on_module_identified: list[Callable[[BoneIOCANNode], None]] = []

        # SDO and LSS traffic of this controller go one at a time: the bus
        # queue is short and a module has a single SDO server.
        self._bus_lock = asyncio.Lock()
        self._classifying: set[int] = set()
        self._registered_blacks: set[int] = set()
        # Slave: what the inputs send the master (TPDO2) and leave in 0x2110.
        self._input_states = 0
        self._input_seq = 0
        # Slave: input number -> when the hold it last sent began.
        self._held: dict[int, float | None] = {}
        # Slave: the CRC of the description in 0x2120, and when it was last built.
        self._description_crc: int | None = None
        self._described_at = float("-inf")
        self._description_error: str | None = None
        # Master: Home Assistant entities of slaves without a network.
        self.slave_entities: CANSlaveEntities | None = None
        if manager is not None and self._mode == "master":
            from boneio.core.manager.can_slave_ha import CANSlaveEntities

            self.slave_entities = CANSlaveEntities(manager)

        # LSS master (handles_modules only)
        self.lss_history: deque[dict[str, Any]] = deque(maxlen=20)
        self._lss: LssScanner | None = None
        self._lss_task: asyncio.Task | None = None
        self._scan_running = False
        self._foreign_waiting = False
        self._started_at = 0.0
        self._other_master_seen_at: float | None = None
        self._other_master_warned_at: float | None = None
        self._published_offline: set[str] = set()

    @property
    def is_enabled(self) -> bool:
        """Check if CANopen is enabled in configuration."""
        return self._enabled and CANOPEN_AVAILABLE

    @property
    def is_connected(self) -> bool:
        """Check if connected to CAN bus."""
        return self._client is not None and self._client.is_connected

    @property
    def trouble(self) -> str | None:
        """What is wrong with the bus as this controller sees it, or None."""
        if not self.is_enabled:
            return "it is turned on in the configuration, but the canopen library is not installed"
        if not self._running:
            return "it did not start"
        if self._bus_off_restarts:
            return "the bus keeps failing (bus-off): usually nobody else answers on it"
        if self._receive_lost:
            return "the interface went down"
        if self.other_master:
            return "another CAN master is on the bus; only one may be, the other controller has to be a slave"
        return None

    @property
    def handles_modules(self) -> bool:
        """Whether this controller looks after Edge Input 4 modules.

        Only the master does: it recognises nodes over SDO, gives modules
        node-ids and takes their inputs. Two controllers asking one module at
        once would get each other's SDO answers. The one place to change if
        slaves get modules too.
        """
        return self._mode == "master"

    @property
    def node_id(self) -> int | str:
        """Get local node ID (int after start, may be 'auto' before)."""
        return self._node_id

    @property
    def nodes(self) -> dict[int, BoneIOCANNode]:
        """Get dictionary of discovered nodes."""
        return self._nodes

    async def start(self) -> bool:
        """Start CANopen manager.

        Connects to CAN bus and starts heartbeat/monitoring tasks.

        Returns:
            True if started successfully.
        """
        if not self.is_enabled:
            if not self._enabled:
                _LOGGER.info("CANopen is disabled in configuration (enabled: false)")
            elif not CANOPEN_AVAILABLE:
                _LOGGER.warning(
                    "CANopen is enabled in configuration but canopen library is not installed. "
                    "Install with: pip install canopen-asyncio"
                )
            return False

        if self._running:
            _LOGGER.warning("CANopen manager already running")
            return True

        try:
            # Resolve node_id if set to 'auto'
            if self._node_id == "auto" or (isinstance(self._node_id, str) and self._node_id.lower() == "auto"):
                from boneio.hardware.can.node_id import resolve_node_id

                mac = ""
                config_dir = ""
                if self._manager is not None:
                    mac = self._manager.config_helper.network_info.get("mac", "")
                    config_dir = os.path.dirname(self._manager._config_file_path)
                self._node_id = resolve_node_id(self._node_id, mac, config_dir)

            # Auto-setup CAN interface if configured
            if self._auto_setup:
                from boneio.hardware.can.interface import (
                    interface_exists,
                    setup_can_interface,
                )

                # On a BeagleBone the c_can driver can register can0 well after
                # boneIO starts (82 s into boot against boneIO's check at 78 s).
                waited = 0.0
                while not interface_exists(self._channel):
                    if waited >= self.INTERFACE_WAIT_SECONDS:
                        _LOGGER.error("CAN interface %s does not exist in the system", self._channel)
                        return False
                    if waited == 0:
                        _LOGGER.info("Waiting for CAN interface %s to appear", self._channel)
                    await asyncio.sleep(self.INTERFACE_POLL_SECONDS)
                    waited += self.INTERFACE_POLL_SECONDS
                # Load the backend while the helper brings up can0. The socket
                # must still wait for successful setup, including the bitrate.
                async with asyncio.TaskGroup() as tasks:
                    if self.CLIENT_INTERFACE == "socketcan":
                        tasks.create_task(asyncio.to_thread(importlib.import_module, "can.interfaces.socketcan"))
                    ready = await setup_can_interface(self._channel, self._bitrate)
                if not ready:
                    _LOGGER.error("Failed to auto-setup CAN interface %s", self._channel)
                    return False

            # Create and connect client (node_id is guaranteed int after resolve)
            self._client = CANopenClient(
                channel=self._channel,
                bitrate=self._bitrate,
                node_id=int(self._node_id),
                interface=self.CLIENT_INTERFACE,
                identity_serial=self._identity_serial(),
            )

            if not await self._client.connect():
                _LOGGER.error("Failed to connect to CAN bus")
                return False

            # Register callbacks
            self._client.add_heartbeat_callback(self._on_heartbeat)
            self._client.add_pdo_callback(self._on_pdo)
            self._client.add_sdo_node_id_callback(self._on_sdo_node_id_write)
            self._client.add_sdo_config_callback(self._on_sdo_config_write)

            # Check for node_id collision (listen 3s for heartbeats)
            collision = await self._check_node_id_collision(self.COLLISION_LISTEN_SECONDS)
            if collision:
                _LOGGER.warning(
                    "Node ID %d collision detected, cannot start CANopen",
                    self._node_id,
                )
                await self._client.disconnect()
                self._client = None
                return False

            # Boot-up (CiA 301): a node that held our number re-checks what we are.
            await self._client.send_heartbeat(NMTState.BOOT_UP)
            self._started_at = self._now()

            # Start background tasks
            self._running = True
            self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())
            self._monitor_task = asyncio.create_task(self._monitor_loop())

            if self._mode == "slave" and self._manager is not None:
                self._manager.event_bus.add_event_listener(
                    event_type="output", entity_id="", listener_id="can_output_state", target=self._on_output_event
                )
                await self._send_all_output_states()
                self._log_can_outputs()
                self._input_states = self._current_input_states()
                self._client.set_input_states(self._input_states)
                self._update_description()
                self._send_all_cover_states()
                self._manager.event_bus.add_event_listener(
                    event_type="cover", entity_id="", listener_id="can_cover_state", target=self._on_cover_event
                )
                self._manager.event_bus.add_event_listener(
                    event_type="input", entity_id="", listener_id="can_input_event", target=self._on_input_event
                )

            if self.handles_modules and self._client.network is not None:
                self._lss = LssScanner(self._client.network, self.LSS_RESPONSE_TIMEOUT)
                self._lss_task = asyncio.create_task(self._lss_loop())

            _LOGGER.info(
                "CANopen manager started: channel=%s, bitrate=%d, node_id=%d, mode=%s",
                self._channel,
                self._bitrate,
                self._node_id,
                self._mode,
            )
            return True

        except Exception as e:
            _LOGGER.error("Failed to start CANopen manager: %s", e)
            self._running = False
            return False

    async def _handle_bus_state(self, can_state: str, now: float) -> None:
        """Restart a bus-off interface, backing off while it keeps failing.

        Args:
            can_state: State reported by the interface (e.g. ``BUS-OFF``).
            now: Monotonic time of the check.
        """
        if can_state != "BUS-OFF":
            if self._bus_off_restarts and now - self._last_bus_off_restart >= BUS_OFF_HEALTHY_RESET:
                _LOGGER.info("CAN bus on %s is healthy again", self._channel)
                self._bus_off_restarts = 0
            return
        if now < self._next_bus_off_restart:
            return

        self._bus_off_restarts += 1
        delay = min(2.0**self._bus_off_restarts, BUS_OFF_RESTART_MAX_DELAY)
        self._last_bus_off_restart = now
        self._next_bus_off_restart = now + delay
        _LOGGER.warning(
            "CAN bus-off detected on %s (%d in a row), restarting interface; next restart no sooner than in %.0fs. "
            "Repeated bus-off usually means no other node acknowledges: check wiring and termination.",
            self._channel,
            self._bus_off_restarts,
            delay,
        )
        from boneio.hardware.can.interface import restart_can_interface

        if await restart_can_interface(self._channel, self._bitrate):
            _LOGGER.info("CAN interface %s restarted successfully", self._channel)
        else:
            _LOGGER.error("Failed to restart CAN interface %s", self._channel)

    async def _keep_receiving(self, now: float) -> None:
        """Listen again once the interface is back after going down.

        python-can's receive thread ends for good when the interface goes
        down under it - a full restart out of bus-off, the panel bringing it
        up again, ``ip link set down``: this controller would hear nothing
        and fail every send until boneIO restarts. Once the interface is up
        (brought up here, with auto_setup) the bus is opened again, and the
        node announces itself; a slave sends its states, as after a start.

        ``now`` is monotonic.
        """
        client = self._client
        if client is None or client.receiving:
            self._receive_lost = False
            return
        if not self._receive_lost:
            self._receive_lost = True
            _LOGGER.warning("CAN %s stopped receiving (the interface went down?); waiting for it", self._channel)
        if now < self._next_receive_retry:
            return
        self._next_receive_retry = now + self.RECEIVE_RETRY_SECONDS
        from boneio.hardware.can.interface import interface_is_up, setup_can_interface

        if not interface_is_up(self._channel) and not (
            self._auto_setup and await setup_can_interface(self._channel, self._bitrate)
        ):
            return
        # No sender may still be using the old socket during replacement.
        await self._stop_heartbeat()
        if not self._running or not client.reopen():
            return
        self._receive_lost = False
        _LOGGER.warning("CAN %s is receiving again", self._channel)
        await client.send_heartbeat(NMTState.BOOT_UP)
        self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())
        if self._mode == "slave":
            await self._send_all_output_states()
            self._send_all_cover_states()

    async def _check_node_id_collision(self, listen_seconds: float = 3.0) -> bool:
        """Check if another node on the bus uses the same node_id.

        Listens for heartbeat messages for `listen_seconds`. If a heartbeat
        from our own node_id is received, a collision is detected.

        Args:
            listen_seconds: How long to listen for collisions.

        Returns:
            True if collision detected.
        """
        collision_detected = False
        own_id = int(self._node_id)

        def _collision_cb(node_id: int, state: str) -> None:
            nonlocal collision_detected
            if node_id == own_id:
                collision_detected = True

        # Temporarily register collision callback
        if self._client is not None:
            self._client.add_heartbeat_callback(_collision_cb)

        _LOGGER.info("Checking for node_id %d collision (%0.1fs)...", own_id, listen_seconds)
        await asyncio.sleep(listen_seconds)

        # Remove temporary callback
        if self._client is not None and _collision_cb in self._client._heartbeat_callbacks:
            self._client._heartbeat_callbacks.remove(_collision_cb)

        if collision_detected and await self._is_edge_input4(own_id):
            # The module gives the number up as soon as it hears our heartbeat
            # (firmware rule) and waits for a new one from the LSS master.
            _LOGGER.info(
                "A CAN input controller is on node_id %d; starting anyway - it gives the number up "
                "when it hears this controller and gets a new one by LSS",
                own_id,
            )
            return False

        if collision_detected:
            _LOGGER.warning("Collision: another node is using node_id %d", own_id)
        else:
            _LOGGER.info("No node_id collision detected for %d", own_id)

        return collision_detected

    async def _is_edge_input4(self, node_id: int) -> bool:
        """Whether the node answering on ``node_id`` is a known module."""
        if self._client is None:
            return False
        try:
            product = await self._read_u32(node_id, 0x1018, 2)
            vendor = await self._read_u32(node_id, 0x1018, 1)
        except (TimeoutError, canopen.SdoAbortedError, canopen.SdoCommunicationError, ConnectionError, RuntimeError):
            return False
        return (vendor, product) in KNOWN_MODULES

    async def stop(self) -> None:
        """Stop CANopen manager."""
        if self.slave_entities is not None:
            self.slave_entities.cancel_pending()
        if not self._running:
            return

        self._running = False

        if self._mode == "slave" and self._manager is not None:
            self._manager.event_bus.remove_event_listener(listener_id="can_output_state")
            self._manager.event_bus.remove_event_listener(listener_id="can_input_event")
            self._manager.event_bus.remove_event_listener(listener_id="can_cover_state")

        # Cancel background tasks
        await self._stop_heartbeat()

        for task in list(self._background_tasks):
            task.cancel()
        for task in list(self._background_tasks):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._background_tasks.clear()
        self._classifying.clear()

        if self._lss_task:
            self._lss_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._lss_task
            self._lss_task = None
        if self._lss is not None:
            self._lss.close()
            self._lss = None

        if self._monitor_task:
            self._monitor_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._monitor_task
            self._monitor_task = None

        # Disconnect client
        if self._client:
            await self._client.disconnect()
            self._client = None

        _LOGGER.info("CANopen manager stopped")

    async def send_output_state(
        self,
        output_index: int,
        state: int,
        brightness: int = 0,
    ) -> bool:
        """Send output state change to CAN bus.

        Other boneIO devices on the bus will receive this and can
        react accordingly (e.g., for synchronized lighting).

        Args:
            output_index: Output index (0-47)
            state: State (0=OFF, 1=ON)
            brightness: Brightness for dimmers (0-255)

        Returns:
            True if sent successfully.
        """
        if not self.is_connected or self._client is None:
            return False

        return await self._client.send_output_state(output_index, state, brightness)

    async def send_command_to_node(
        self,
        target_node_id: int,
        output_index: int,
        state: int,
        brightness: int = 0,
    ) -> bool:
        """Send output command to a specific node via RPDO.

        Args:
            target_node_id: Target CAN node ID (1-127).
            output_index: Output index on the target device (0-47).
            state: Desired state (0=OFF, 1=ON).
            brightness: Brightness level (0-255).

        Returns:
            True if sent successfully.
        """
        if not self.is_connected or self._client is None:
            return False

        return await self._client.send_command_to_node(target_node_id, output_index, state, brightness)

    async def assign_node_id(self, target_node_id: int, new_node_id: int) -> bool:
        """Assign a new Node ID to a target slave via SDO.

        Args:
            target_node_id: Current Node ID (usually UNCONFIGURED_NODE_ID, 127).
            new_node_id: New Node ID to assign.

        Returns:
            True if sent successfully.
        """
        if not self.is_connected or self._client is None:
            return False

        # 0x2000 is Set Node ID
        data = bytes([new_node_id])
        success = await self._client.send_sdo_download(target_node_id, 0x2000, data)
        if success:
            _LOGGER.info("Assigned new Node ID %d to Node %d", new_node_id, target_node_id)
        return success

    async def send_config(self, target_node_id: int, config_yaml: str) -> bool:
        """Send a configuration string to a target slave via SDO.

        Args:
            target_node_id: Target CAN node ID.
            config_yaml: YAML configuration payload string.

        Returns:
            True if sent successfully.
        """
        if not self.is_connected or self._client is None:
            return False

        data = config_yaml.encode("utf-8")
        # 0x2001 is Configuration Payload
        success = await self._client.send_sdo_download(target_node_id, 0x2001, data)
        if success:
            # 0x2002 is Trigger Configuration Update
            success = await self._client.send_sdo_download(target_node_id, 0x2002, bytes([1]))
            if success:
                _LOGGER.info("Successfully pushed configuration to Node %d", target_node_id)
        return success

    def add_output_state_callback(
        self,
        callback: Callable[[int, int, int], None],
    ) -> None:
        """Add callback for received output state changes.

        Args:
            callback: Function(node_id, output_index, state) called on reception.
        """
        self._output_state_callbacks.append(callback)

    def get_node(self, node_id: int) -> BoneIOCANNode | None:
        """Get node by ID.

        Args:
            node_id: Node ID to look up.

        Returns:
            BoneIOCANNode if found, None otherwise.
        """
        return self._nodes.get(node_id)

    def get_online_nodes(self) -> list[BoneIOCANNode]:
        """Get list of online nodes.

        Returns:
            List of nodes that have sent heartbeat recently.
        """
        return [node for node in self._nodes.values() if node.is_online]

    async def _stop_heartbeat(self) -> None:
        """Stop the sender before disconnect or bus replacement."""
        if self._heartbeat_task:
            self._heartbeat_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._heartbeat_task
            self._heartbeat_task = None

    async def _heartbeat_loop(self) -> None:
        """Keep the one-second cadence independent of cold HTTP requests.

        The thread may bridge two missed ticks, but must stop announcing
        OPERATIONAL if the controller loop no longer makes progress. Never
        queue a backlog of frames to send when the controller comes back.
        """
        client = self._client
        if client is None:
            return
        interval = HEARTBEAT_INTERVAL
        stopped = threading.Event()
        last_progress = time.monotonic()
        loop_id = threading.get_ident()

        def transmit() -> None:
            deadline = time.monotonic() + interval
            report_at: dict[str, float] = {}
            while not stopped.wait(interval):
                now = time.monotonic()
                late = now - deadline
                age = now - last_progress
                receiving = client.receiving
                if age > 2.5 * interval:
                    result = "loop-stalled"
                elif not receiving:
                    result = "receiver-down"
                else:
                    sent = client.send_heartbeat_now(NMTState.OPERATIONAL)
                    result = "failed" if sent is False else "sent"
                elapsed = time.monotonic() - now
                if (result != "sent" or late + elapsed >= 0.25) and now >= report_at.get(result, 0.0):
                    # A late wake-up should not silence a subsequent skipped
                    # frame. Diagnostic failure must not stop transmission.
                    report_at[result] = now + 10
                    with contextlib.suppress(Exception):
                        _LOGGER.warning(
                            "HB timing %s: wake_late=%.3fs loop_age=%.3fs receiving=%s send=%.3fs loop=%s",
                            result, late, age, receiving, elapsed, _loop_location(loop_id),
                        )
                deadline = time.monotonic() + interval

        await client.send_heartbeat(NMTState.OPERATIONAL)
        sender = threading.Thread(target=transmit, name="can-heartbeat", daemon=True)
        try:
            sender.start()
        except RuntimeError as err:
            _LOGGER.warning("Using event loop for CAN heartbeat: %s", err)
            while self._running:
                await asyncio.sleep(interval)
                await client.send_heartbeat(NMTState.OPERATIONAL)
            return
        try:
            while self._running:
                await asyncio.sleep(interval / 2)
                last_progress = time.monotonic()
        finally:
            stopped.set()
            sender.join()

    async def _monitor_loop(self) -> None:
        """Background task for monitoring node timeouts and bus-off recovery."""
        _LOGGER.debug("Monitor loop started")

        while self._running:
            try:
                await self._keep_receiving(time.monotonic())
                self._check_node_timeouts(self._now())
                self._check_module_availability(self._now())
                if self._mode == "slave" and self._now() - self._described_at >= self.DESCRIBE_SECONDS:
                    self._update_description()

                # Check for bus-off and auto-restart
                # The state needs an `ip` process, too dear every second on
                # a BeagleBone; carrier is a file read and drops at bus-off.
                if self._restart_on_error:
                    from boneio.hardware.can.interface import carrier_is_up, get_can_state

                    # Reading carrier can block while the kernel configures
                    # network devices. Never hold up GPIO waiting for sysfs.
                    up = await asyncio.to_thread(carrier_is_up, self._channel)
                    can_state = "UP" if up else await get_can_state(self._channel)
                    await self._handle_bus_state(can_state, time.monotonic())

                await asyncio.sleep(1.0)
            except asyncio.CancelledError:
                break
            except Exception as e:
                _LOGGER.error("Error in monitor loop: %s", e)
                await asyncio.sleep(1.0)

        _LOGGER.debug("Monitor loop stopped")

    def _check_node_timeouts(self, now: float) -> None:
        """A node whose heartbeat stopped for NODE_TIMEOUT is offline - said once, not every second.

        ``now`` is monotonic (:meth:`_now`). A module, or a Black known by its
        serial, is reported by :meth:`_check_module_availability` ("went
        silent") instead.
        """
        for node in self._nodes.values():
            if node.last_heartbeat is None:
                continue  # found by the SDO sweep, sends no heartbeat to miss
            if node.last_seen is None or node.timed_out or now - node.last_seen <= NODE_TIMEOUT:
                continue
            node.timed_out = True
            node.nmt_state = NMTState.PRE_OPERATIONAL
            reported = node.kind is NodeKind.EDGE_INPUT4 or (node.kind is NodeKind.BLACK and node.serial)
            if not reported:
                _LOGGER.warning("Node %d timed out (no heartbeat for %.1fs)", node.node_id, now - node.last_seen)

    def _on_sdo_node_id_write(self, new_node_id: int) -> None:
        """Handle SDO request to change Node ID.

        Saves the new Node ID to config directory and restarts the CAN service.
        """
        if self._mode == "master":
            _LOGGER.warning("Master received SDO Node ID change request, ignoring.")
            return

        _LOGGER.info("Received SDO command to assign new Node ID: %d", new_node_id)

        from boneio.hardware.can.node_id import persist_node_id

        if self._manager is not None:
            config_dir = os.path.dirname(self._manager._config_file_path)
            if persist_node_id(config_dir, new_node_id):
                _LOGGER.info("Successfully persisted new Node ID. Restarting interface.")
                if self._auto_setup:
                    from boneio.hardware.can.interface import restart_can_interface

                    asyncio.create_task(restart_can_interface(self._channel, self._bitrate))
                # Also, we should restart boneIO, or update `self._node_id`.
                # Since restart_can_interface doesn't restart the app, we need to restart the CANopenClient.
                asyncio.create_task(self._restart_canopen_manager())

    def _on_sdo_config_write(self, config_str: str) -> None:
        """Handle SDO request to update configuration.

        Called on the event loop as the frame arrives. Checking the payload
        takes a full validation — a couple of seconds on a BeagleBone — so
        the work runs in the background.
        """
        if self._mode == "master":
            _LOGGER.warning("Master received SDO Config Update request, ignoring.")
            return

        _LOGGER.info("Received SDO command to update configuration.")

        if self._manager is None:
            return
        task = asyncio.create_task(self._apply_sdo_config(config_str))
        # The loop holds tasks weakly; without this one could be collected
        # halfway through replacing the configuration.
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _apply_sdo_config(self, config_str: str) -> None:
        """Validate, store and load a configuration pushed over CAN."""
        if self._manager is None:
            return
        config_path = self._manager._config_file_path
        try:
            stored = await asyncio.to_thread(
                _store_sdo_config, config_path, config_str
            )
        except Exception as err:
            _LOGGER.error("Failed to write new config: %s", err, exc_info=True)
            return
        if not stored:
            return
        # Looked up, not imported: a slave without its own network runs no web
        # server. With one, the open panels are told, as of any reload.
        web = sys.modules.get("boneio.webui.routes.config_core")
        try:
            if web is not None and web.runs(self._manager):
                await web.reload_configuration(None)
            else:
                await self._manager.reload_config()
        except Exception as err:
            _LOGGER.error("Reload after SDO config update failed: %s", err, exc_info=True)

    async def _restart_canopen_manager(self) -> None:
        """Restart the CANopen manager with the newly persisted Node ID."""
        _LOGGER.info("Restarting CANopen manager...")
        await self.stop()
        # the next start will pick up the new ID via `resolve_node_id` or we can set `self._node_id` to 'auto'
        self._node_id = "auto"
        await asyncio.sleep(1.0)
        await self.start()

    def _identity_serial(self) -> int:
        """0x1018:4 of this controller: the low 32 bits of its MAC."""
        try:
            mac = self._manager.config_helper.network_info.get("mac", "") if self._manager else ""
            return int(str(mac).replace(":", "").replace("-", ""), 16) & 0xFFFFFFFF
        except (AttributeError, TypeError, ValueError):
            return 0

    def _on_heartbeat(self, node_id: int, state: str) -> None:
        """Handle received heartbeat message.

        A node is only taken for what it is once its 0x1018 says so: see
        :meth:`_classify`.

        Args:
            node_id: Node ID of sender
            state: NMT state string
        """
        if node_id == self._node_id:
            return  # Ignore own heartbeat

        nmt_state = _STATE_MAP.get(state, NMTState.OPERATIONAL)

        node = self._ensure_node(node_id)
        node.update_heartbeat(time.time(), nmt_state)
        node.last_seen = self._now()

        if nmt_state is NMTState.BOOT_UP:
            node.last_seq = None  # a restarted module counts its events from 0
        if not self.handles_modules or self._client is None:
            return
        if node.kind is NodeKind.BLACK:
            self._register_black(node)  # again after a reload of remote_devices
        self._maybe_classify(node, boot_up=nmt_state is NMTState.BOOT_UP)

    @staticmethod
    def _now() -> float:
        """Monotonic: a BeagleBone has no RTC, and NTP moves the wall clock at boot."""
        return time.monotonic()

    def _ensure_node(self, node_id: int) -> BoneIOCANNode:
        node = self._nodes.get(node_id)
        if node is None:
            node = self._nodes[node_id] = BoneIOCANNode(node_id=node_id)
            _LOGGER.info("Discovered new CANopen node: %d", node_id)
        return node

    def _maybe_classify(self, node: BoneIOCANNode, boot_up: bool = False) -> None:
        """Ask a node what it is, unless known, being asked, or backing off."""
        if boot_up:
            # Started again - possibly a different device on this node-id now:
            # ask again, but keep what it was meanwhile, so a module's first
            # frames after a restart are not dropped.
            node.next_classify_at = 0.0
            node.classify_failures = 0
        if (
            (node.kind is NodeKind.UNKNOWN or boot_up)
            and node.node_id not in self._classifying
            and time.monotonic() >= node.next_classify_at
        ):
            self._classifying.add(node.node_id)
            task = asyncio.create_task(self._classify(node))
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)

    def _adopt_swept_nodes(self) -> None:
        """Nodes that answered the SDO sweep but send no heartbeat (0x1017 = 0)."""
        if self._client is None or self._client.network is None or not self.handles_modules:
            return
        for node_id in list(self._client.network.scanner.nodes):
            if node_id != self._node_id and node_id not in self._nodes:
                node = self._ensure_node(node_id)
                node.last_seen = self._now()
                self._maybe_classify(node)

    async def _read_u32(self, node_id: int, index: int, subindex: int) -> int:
        if self._client is None:
            raise ConnectionError("CAN is not connected")
        data = await self._client.sdo_upload(node_id, index, subindex, timeout=self.CLASSIFY_SDO_TIMEOUT)
        return int.from_bytes(data[:4], "little")

    async def _classify(self, node: BoneIOCANNode) -> None:
        """Find out what a node is from its 0x1018 (product, then vendor).

        A Edge Input 4 module also gives its serial, firmware version,
        heartbeat period and current input states: TPDO1 only comes on a
        change, and this controller may have started after the module.
        """
        node_id = node.node_id
        try:
            async with self._bus_lock:
                if self._client is None:
                    return
                try:
                    product = await self._read_u32(node_id, 0x1018, 2)
                    vendor = await self._read_u32(node_id, 0x1018, 1)
                except canopen.SdoAbortedError:
                    self._set_kind(node, NodeKind.FOREIGN)
                    return
                if product == BLACK_PRODUCT and vendor == 0:
                    node.serial = f"{await self._read_u32(node_id, 0x1018, 4):08x}"
                    node.revision = await self._read_u32(node_id, 0x1018, 3)
                    try:
                        fw = await self._client.sdo_upload(node_id, 0x100A, 0, timeout=self.CLASSIFY_SDO_TIMEOUT)
                        node.fw_version = fw.rstrip(b"\0").decode("ascii", "replace")
                    except canopen.SdoAbortedError:
                        node.fw_version = None  # a Black from before it said its version
                    if node.revision != BLACK_REVISION:
                        _LOGGER.warning(
                            "Black %s (node %d, boneIO %s) speaks CAN revision %d, this controller %d: outputs "
                            "and inputs over CAN may not match. Update both to the same version, over the network.",
                            node.serial, node_id, node.fw_version or "older", node.revision, BLACK_REVISION,
                        )
                    try:
                        low = await self._read_u32(node_id, BLACK_INPUT_STATES, 1)
                        high = await self._read_u32(node_id, BLACK_INPUT_STATES, 2)
                        bits = low | high << 32
                        node.input_states = [bits >> n & 1 for n in range(64)]
                    except canopen.SdoAbortedError:
                        node.input_states = None  # a Black from before inputs went over CAN
                    await self._read_description(node)
                    node.heartbeat_ms = int(HEARTBEAT_INTERVAL * 1000)
                    self._set_kind(node, NodeKind.BLACK)
                    return
                if (vendor, product) not in KNOWN_MODULES:
                    node.vendor = vendor
                    self._set_kind(node, NodeKind.FOREIGN)
                    return
                serial = await self._read_u32(node_id, 0x1018, 4)
                fw = await self._client.sdo_upload(node_id, 0x100A, 0, timeout=self.CLASSIFY_SDO_TIMEOUT)
                hb = await self._read_u32(node_id, 0x1017, 0)
                states = [await self._read_u32(node_id, index, 1) & 0xFF for index in EDGE_INPUT4_STATE_OBJECTS]
                masks = [await self._read_u32(node_id, EDGE_INPUT4_EVENT_MASK, n) & 0xFF for n in range(1, 5)]
            node.vendor = vendor
            node.event_masks = masks
            node.serial = f"{serial:08x}"
            node.fw_version = fw.rstrip(b"\0").decode("ascii", "replace")
            node.heartbeat_ms = hb & 0xFFFF
            node.input_states = states
            self._set_kind(node, NodeKind.EDGE_INPUT4)
        except (TimeoutError, canopen.SdoAbortedError, canopen.SdoCommunicationError, ConnectionError,
                RuntimeError) as err:
            node.classify_failures += 1
            delay = min(2.0**node.classify_failures, CLASSIFY_RETRY_MAX_DELAY)
            node.next_classify_at = time.monotonic() + delay
            _LOGGER.debug("Node %d did not say what it is (%s); asking again in %.0fs", node_id, err, delay)
        finally:
            self._classifying.discard(node_id)

    def _set_kind(self, node: BoneIOCANNode, kind: NodeKind) -> None:
        """Record what a node is and act on it."""
        node.kind = kind
        node.classify_failures = 0
        _LOGGER.info(
            "CANopen node %d is %s%s",
            node.node_id,
            kind.value,
            f" (serial {node.serial}, firmware {node.fw_version})" if kind is NodeKind.EDGE_INPUT4 else "",
        )
        if kind is NodeKind.BLACK:
            self._register_black(node)
            self._bind_module(node)
            if node.description is not None:
                self._keep_description(node)
        elif kind is NodeKind.EDGE_INPUT4:
            self._bind_module(node)
            for callback in self.on_module_identified:
                try:
                    callback(node)
                except Exception as e:
                    _LOGGER.error("Error in module identified callback: %s", e)

    def _register_black(self, node: BoneIOCANNode) -> None:
        """Make another Black controllable from actions (``can_<node-id>``)."""
        if self._manager is None:
            return
        device_id = f"can_{node.node_id}"
        if node.node_id in self._registered_blacks and self._manager.remote_devices.get_device(device_id) is not None:
            return
        from boneio.core.remote.can import CANRemoteDevice

        self._manager.remote_devices.add_device(CANRemoteDevice(node=node, canopen_manager=self))
        self._registered_blacks.add(node.node_id)
        for cover in self._manager.covers._covers.values():
            if getattr(cover, "device_id", None) == device_id:
                cover._resolve_device_manager()

    def _on_pdo(self, cob_id: int, data: bytes) -> None:
        """Handle received PDO message.

        Handles two PDO types:
        - TPDO1 (0x180 + node_id): output state broadcast from other nodes
        - RPDO1 (0x200 + node_id): command addressed to us from master

        Args:
            cob_id: COB-ID of the message
            data: PDO data
        """
        # RPDO1: 0x200 + our_node_id — command addressed to us (slave mode)
        if cob_id == 0x200 + int(self._node_id) and len(data) >= 3:
            output_index = data[0]
            state = data[1] & 0x03
            brightness = data[2]
            sender_id = data[3] if len(data) > 3 else 0
            if not self._command_allowed(sender_id):
                return
            _LOGGER.info(
                "Received command from node %d: output=%d, state=%d",
                sender_id,
                output_index,
                state,
            )
            # Execute locally via Manager
            if self._manager is not None:
                asyncio.get_event_loop().create_task(
                    self._execute_local_output_command(output_index, state, brightness)
                )
            return

        if cob_id == 0x300 + int(self._node_id) and len(data) >= 4:
            cover_index, command, value, sender_id = data[:4]
            if self._mode == "slave" and self._command_allowed(sender_id) and self._manager is not None:
                task = asyncio.create_task(self._execute_local_cover_command(cover_index, command, value))
                self._background_tasks.add(task)
                task.add_done_callback(self._background_tasks.discard)
            return
        if cob_id == LSS_MASTER_COB_ID:
            self._on_other_lss_master()
            return
        if 0x381 <= cob_id <= 0x3FF:
            node = self._nodes.get(cob_id & 0x7F)
            if node is not None and node.kind is NodeKind.BLACK and len(data) >= 4:
                node.covers[data[0]] = (data[1], data[2], data[3])
                self._slave_cover_state(node, data[0])
            return
        if 0x481 <= cob_id <= 0x4FF:
            self._on_description_crc(cob_id & 0x7F, data)
            return
        if not (0x181 <= cob_id <= 0x1FF or 0x281 <= cob_id <= 0x2FF):
            return
        node_id = cob_id & 0x7F
        node = self._nodes.get(node_id)
        if node_id == self._node_id or node is None:
            return
        if node.kind is NodeKind.EDGE_INPUT4:
            self._module_frame(node, cob_id, data)
            return
        if node.kind is not NodeKind.BLACK:
            # Not interpreted until 0x1018 says what sent it: an Edge Input 4
            # sends its input states on this same COB-ID.
            _LOGGER.debug("PDO 0x%03X from unrecognised node %d ignored", cob_id, node_id)
            return

        if cob_id >= 0x281:
            if len(data) == 4:
                self._black_input_frame(node, data)
            return

        # TPDO1: 0x180 + node_id — output state broadcast from another Black
        # (8 bytes; a module that took this node-id sends 4)
        if cob_id <= 0x1FF and len(data) == 8:
            try:
                msg = OutputStateMessage.from_bytes(data)
                _LOGGER.debug(
                    "Received output state from node %d: output=%d, state=%d",
                    node_id,
                    msg.output_index,
                    msg.state,
                )

                # Update node state
                if node_id in self._nodes:
                    self._nodes[node_id].update_output(msg.output_index, msg.state)
                    self._nodes[node_id].brightness[msg.output_index] = msg.brightness
                self._slave_output_state(node, msg.output_index, msg.state)

                # Call registered callbacks
                for callback in self._output_state_callbacks:
                    try:
                        callback(node_id, msg.output_index, msg.state)
                    except Exception as e:
                        _LOGGER.error("Error in output state callback: %s", e)

            except Exception as e:
                _LOGGER.error("Failed to parse PDO data: %s", e)

    # ------------------------------------------------------------ LSS master

    def _record(self, event: str, serial: str | None = None, node_id: int | None = None) -> dict[str, Any]:
        """Add an entry to the LSS history the Diagnostics panel shows, and log it."""
        entry = {"time": time.time(), "event": event, "serial": serial, "node_id": node_id}
        self.lss_history.append(entry)
        if event == "assigned":
            _LOGGER.info("CAN input controller %s got node-id %d", serial, node_id)
        elif event == "no_free_id":
            _LOGGER.error("CAN input controller %s is waiting for a node-id, but none is free (2-127)", serial)
        elif event == "foreign_waiting":
            _LOGGER.info("A device that is not a boneIO module waits for a node-id on CAN; it gets none from here")
        else:
            _LOGGER.error("Giving CAN input controller %s a node-id failed", serial)
        return entry

    @staticmethod
    def _next_free_id(occupied: set[int]) -> int | None:
        """Lowest node-id from 2 up that nobody uses (1 is usually the master)."""
        return next((n for n in range(2, 128) if n not in occupied), None)

    def _occupied_ids(self) -> set[int]:
        """Node-ids in use: heard on the bus, ours, and nodes silent for under 5 minutes."""
        occupied = {int(self._node_id)}
        if self._client is not None and self._client.network is not None:
            occupied.update(self._client.network.scanner.nodes)
        now = self._now()
        occupied.update(
            n for n, node in self._nodes.items()
            if node.last_seen is not None and now - node.last_seen < self.NODE_ID_HOLD_SECONDS
        )
        return occupied

    async def sweep_sdo(self) -> None:
        """Ask every node-id for 0x1000, so nodes without heartbeat show up too.

        Paced: the CAN adapter's transmit queue holds only a few frames. Under
        the bus lock: an answer to it would land in a node's SDO client while
        that node is being recognised.
        """
        network = self._client.network if self._client is not None else None
        if network is None:
            return
        async with self._bus_lock:
            for n in range(1, 128):
                if n != self._node_id:
                    network.send_message(0x600 + n, b"\x40\x00\x10\x00\x00\x00\x00\x00")
                    await asyncio.sleep(0.002)
            await asyncio.sleep(self.SWEEP_LISTEN_SECONDS)
            if self._client is not None:  # stopped meanwhile
                self._client.discard_sdo_responses()

    def _assign_blocking(self, occupied: set[int]) -> list[tuple[str, str | None, int | None]]:
        """Give every waiting known module a free node-id (runs in a thread)."""
        lss = self._lss
        events: list[tuple[str, str | None, int | None]] = []
        if lss is None:
            return events
        while True:
            ident = None
            for vendor, product in KNOWN_MODULES:
                ident = lss.scan_known(vendor, product)
                if ident is not None:
                    break
            if ident is None:
                waiting = lss.anyone_waiting()
                if waiting and not self._foreign_waiting:
                    events.append(("foreign_waiting", None, None))
                self._foreign_waiting = waiting
                return events
            serial = f"{ident[3]:08x}"
            node_id = self._next_free_id(occupied)
            if node_id is None:
                lss.assign_none()
                events.append(("no_free_id", serial, None))
                return events
            try:
                lss.assign(node_id)
            except LssError as err:
                _LOGGER.error("LSS: %s", err)
                events.append(("error", serial, node_id))
                return events
            occupied.add(node_id)
            events.append(("assigned", serial, node_id))

    async def assign_waiting_modules(self) -> list[dict[str, Any]]:
        """Find modules waiting for a node-id (filtered fastscan) and give them one."""
        if self._lss is None:
            return []
        async with self._bus_lock:
            events = await asyncio.to_thread(self._assign_blocking, self._occupied_ids())
        return [self._record(event, serial, node_id) for event, serial, node_id in events]

    async def _lss_loop(self) -> None:
        """Master: sweep once, then look for waiting modules every LSS_INTERVAL."""
        try:
            await self.sweep_sdo()
            self._adopt_swept_nodes()
            while self._running:
                try:
                    await self.assign_waiting_modules()
                except Exception as e:
                    _LOGGER.error("LSS master error: %s", e)
                await asyncio.sleep(self.LSS_INTERVAL)
        except asyncio.CancelledError:
            pass

    async def scan_bus(self) -> dict[str, Any]:
        """Manual scan (Diagnostics): who is on the bus, and number waiting modules.

        Raises:
            RuntimeError: Another scan is still running.
        """
        if self._scan_running:
            raise RuntimeError("scan in progress")
        self._scan_running = True
        try:
            await self.sweep_sdo()
            self._adopt_swept_nodes()
            await self.assign_waiting_modules()
            await asyncio.sleep(self.SCAN_SETTLE_SECONDS)  # boot-ups of what just got a node-id
            return {"nodes": self.nodes_view(), "history": list(self.lss_history)}
        finally:
            self._scan_running = False

    def _command_allowed(self, sender_id: int) -> bool:
        """Whether to run an output command naming ``sender_id`` as its sender.

        Only the configured master's, and only while the CAN permissions let
        another boneIO Black control this one; none without ``master_node_id``.
        The sender byte can be forged by anything on the bus - this stops a
        mistaken sender, not an attacker (docs/CAN.md).
        """
        if self._master_node_id is not None and sender_id == self._master_node_id:
            helper = getattr(self._manager, "config_helper", None)
            if helper is None or client_permissions.allowed(helper, "boneio_black", "control"):
                return True
            refused_by_table = True
        else:
            refused_by_table = False
        now = time.monotonic()
        if now - self._last_rpdo_warning >= 60.0:
            self._last_rpdo_warning = now
            if refused_by_table:
                _LOGGER.warning(
                    "Refused an output command over CAN from master node %d: The CAN permissions turn off "
                    "control for another boneIO Black",
                    sender_id,
                )
            elif self._master_node_id is None:
                _LOGGER.warning(
                    "Refused an output command over CAN from node %d: this slave runs commands only from its "
                    "master, and none is set. To accept this one, add to config.yaml:  can: master_node_id: %d",
                    sender_id,
                    sender_id,
                )
            else:
                _LOGGER.warning(
                    "Refused an output command over CAN from node %d: this slave takes commands only from "
                    "master_node_id %d",
                    sender_id,
                    self._master_node_id,
                )
        return False

    async def _send_all_output_states(self) -> None:
        """Slave: tell the master the state of every output, once."""
        if self._client is not None:
            self._store_output_states()
        for index, (_, output) in self._can_outputs().items():
            await self.send_output_state(
                index, 1 if getattr(output, "state", None) == "ON" else 0, self._brightness(output)
            )

    @staticmethod
    def _brightness(output: Any) -> int:
        """A dimmable output's brightness as CAN carries it (0-255; the output's is 0-65535), else 0."""
        if getattr(output, "output_type", None) != LED:
            return 0
        try:
            value = int(output.brightness)
            # Above 1 the LED is on (PWMOutput.is_active): never 0, which reads as off.
            return max(1 if value > 1 else 0, min(255, round(value / 257)))
        except (AttributeError, TypeError, ValueError):
            return 0

    def _can_outputs(self) -> dict[int, tuple[str, Any]]:
        """Slave: outputs by CAN index - their place in the board's output list.

        Not their order in the configuration: adding or moving an output there
        would make the master's commands switch another relay. An output not
        on one of the board's terminals has no index. Without a board (no
        device_type, pins given by hand) there is no other order to go by:
        the configuration's is used, as before.
        """
        if self._manager is None:
            return {}
        from boneio.core.config.yaml_util import board_output_order

        helper = self._manager.config_helper
        order = board_output_order(getattr(helper, "device_type", ""), getattr(helper, "version", ""))
        outputs = self._manager.outputs
        if not order:
            return dict(enumerate(outputs.get_all_outputs().items()))
        found: dict[int, tuple[str, Any]] = {}
        for output_id, output in outputs.get_all_outputs().items():
            terminal = outputs.boneio_output(output_id) or output_id.lower()
            if terminal in order:
                found[order.index(terminal)] = (output_id, output)
        return found

    def _log_can_outputs(self) -> None:
        """Slave: the output numbers a master's actions use, once at start, to check them against."""
        outputs = self._can_outputs()
        _LOGGER.info(
            "CAN outputs of this slave (number=output): %s",
            ", ".join(f"{i}={oid}" for i, (oid, _) in sorted(outputs.items())) or "none",
        )

    def _on_output_event(self, event: Any) -> None:
        """Slave: an output changed - send its state in TPDO1 (its CAN index)."""
        found = next(((i, o) for i, (oid, o) in self._can_outputs().items() if oid == event.entity_id), None)
        if found is None:
            return
        index, output = found
        state = 1 if event.state.state == "ON" else 0
        if self._client is not None:
            self._store_output_states()
        task = asyncio.create_task(self.send_output_state(index, state, self._brightness(output) if state else 0))
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    def _module_device(self, node: BoneIOCANNode) -> Any:
        """The configured device with this node's serial and kind, if any.

        Looked up each time rather than kept: a config reload makes new
        device objects.
        """
        if self._manager is None or not node.serial:
            return None
        from boneio.core.remote.can import BlackDevice, EdgeInput4Device

        cls = {NodeKind.EDGE_INPUT4: EdgeInput4Device, NodeKind.BLACK: BlackDevice}.get(node.kind)
        if cls is None:
            return None
        serial = int(node.serial, 16)
        for device in self._manager.remote_devices.get_all_devices().values():
            if isinstance(device, cls) and device.serial == serial:
                return device
        return None

    def _bind_module(self, node: BoneIOCANNode) -> None:
        """A module was recognised: bind its device to this node-id."""
        node.last_seq = None
        # The same module on another node-id (it gave that one up): forget it
        # there, so the old number is not taken for this module any more.
        for other in self._nodes.values():
            if other is not node and other.kind is node.kind and other.serial == node.serial:
                other.kind = NodeKind.UNKNOWN
                other.serial = ""
        self._publish_module_online(node, True)
        if not self._attach(node):
            if node.kind is NodeKind.EDGE_INPUT4:
                _LOGGER.info(
                    "CAN input controller %s on node %d is not in remote_devices (yet); add it to use its inputs",
                    node.serial,
                    node.node_id,
                )
            return
        if self._client is not None and node.kind is NodeKind.EDGE_INPUT4:
            task = asyncio.create_task(self.sync_module_modes())
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)

    def _attach(self, node: BoneIOCANNode) -> bool:
        """Bind the module's device to this node-id and publish its input states, no actions run."""
        device = self._module_device(node)
        if device is None:
            return False
        device.bind(node.node_id)
        device.set_online(True)
        if node.input_states is not None:
            device.feed_states(node.input_states, publish_only=True)
        if node.kind is NodeKind.BLACK:
            node.configured_device = device.id
            device.canopen = self
            if node.description is not None:
                device.description = node.description
            self._publish_slave(device, node)
        return True

    def _publish_slave(self, device: Any, node: BoneIOCANNode | None) -> None:
        """Master: a configured slave's entities in Home Assistant, and the output states known.

        Remote covers on the slave get its known cover states, and cover groups
        recompute: a member described only now may have slats.
        """
        if node is not None and device.description is not None:
            for cover in device.description.covers:
                if cover.index in node.covers:
                    device.feed_cover(cover.id, *node.covers[cover.index])
        device.covers_described()
        if self._manager is not None:
            self._manager.covers.refresh_cover_groups()
        if self.slave_entities is None:
            return
        serial = f"{device.serial:08x}"
        self.slave_entities.publish(
            device, serial, device.description, node.fw_version if node else None,
            on_complete=lambda: self._publish_slave_states(device, node),
        )

    def _publish_slave_states(self, device: Any, node: BoneIOCANNode | None) -> None:
        if self.slave_entities is None or node is None or device.description is None:
            return
        for output in device.description.outputs:
            if output.index in node.outputs:
                self.slave_entities.output_state(device.id, output.id, bool(node.outputs[output.index]),
                                                 self._known_brightness(node, output))
        for cover in device.description.covers:
            if cover.index in node.covers:
                self.slave_entities.cover_state(device.id, cover.id, *node.covers[cover.index])

    def attach_configured_modules(self) -> None:
        """Bind recognised modules to devices configured after they were recognised.

        At start the bus recognises a module before remote_devices exist; a
        device added later, or an input switched to a sensor, would otherwise
        have no state until the input changes. Called once remote inputs are
        registered.
        """
        attached: set[str] = set()
        for node in self._nodes.values():
            node.configured_device = None  # set again by _attach while it is still configured
            if node.kind is NodeKind.BLACK:
                self._register_black(node)  # a reload of remote_devices dropped it
            if node.kind in (NodeKind.EDGE_INPUT4, NodeKind.BLACK) and node.reported_online and self._attach(node):
                attached.add(node.serial)
                self._publish_availability(node.serial, True)  # configured after it was recognised
        if self._manager is None or self.slave_entities is None:
            return
        # Slaves not on the bus now keep their entities, from the description
        # read last time: unavailable rather than gone, and not removed by
        # the discovery cleanup at start.
        from boneio.core.remote.can import BlackDevice

        blacks = [d for d in self._manager.remote_devices.get_all_devices().values() if isinstance(d, BlackDevice)]
        for device in blacks:
            serial = f"{device.serial:08x}"
            if serial in attached:
                continue
            device.canopen = self
            if device.description is None:
                stored = self._manager.state_manager.get("can_description", serial)
                if isinstance(stored, dict):
                    try:
                        device.description = SlaveDescription.from_dict(stored)
                    except (TypeError, ValueError) as err:
                        _LOGGER.warning("Stored description of Black %s not read: %s", serial, err)
            self._publish_slave(device, None)
        self.slave_entities.forget({d.id for d in blacks})

    async def sync_module_modes(self) -> None:
        """Tell each module which inputs are buttons and which are sensors.

        What remote_inputs says (``mode``) goes to 0x2100:n; only masks that
        differ are written, then one "save", so the module's flash is not
        rewritten on every start. A failure is retried at the next
        recognition or reload.
        """
        if self._client is None or not self.handles_modules:
            return
        for node in list(self._nodes.values()):
            if node.kind is not NodeKind.EDGE_INPUT4 or node.event_masks is None:
                continue
            device = self._module_device(node)
            if device is None:
                continue
            changes = {
                n: mask for n, mask in device.event_masks().items()
                if 1 <= n <= 4 and node.event_masks[n - 1] != mask
            }
            if not changes:
                continue
            try:
                async with self._bus_lock:
                    for n, mask in changes.items():
                        await self._client.sdo_download(
                            node.node_id, EDGE_INPUT4_EVENT_MASK, n, bytes([mask]), timeout=self.CLASSIFY_SDO_TIMEOUT
                        )
                        node.event_masks[n - 1] = mask
                    await self._client.sdo_download(
                        node.node_id, STORE_PARAMETERS, 1, b"save", timeout=self.CLASSIFY_SDO_TIMEOUT
                    )
                _LOGGER.info(
                    "CAN input controller %s: input mode set (%s) and saved",
                    node.serial,
                    ", ".join(f"{n}: {'button' if m else 'sensor'}" for n, m in sorted(changes.items())),
                )
            except (TimeoutError, canopen.SdoAbortedError, canopen.SdoCommunicationError, ConnectionError,
                RuntimeError) as err:
                _LOGGER.warning("Could not set the input mode of CAN input controller %s: %s", node.serial, err)

    @staticmethod
    def _mismatch(node: BoneIOCANNode) -> str | None:
        """How another Black differs from this one: "revision" (CAN may not work), "version", or None."""
        if node.kind is not NodeKind.BLACK or node.revision is None:
            return None
        if node.revision != BLACK_REVISION:
            return "revision"
        from boneio.version import __version__

        return "version" if node.fw_version != __version__ else None

    def nodes_view(self) -> list[dict[str, Any]]:
        """Nodes for the Diagnostics panel, with what this controller knows of each."""
        view = []
        for node in self._nodes.values():
            entry = node.to_dict()
            device = self._module_device(node) if node.kind in (NodeKind.EDGE_INPUT4, NodeKind.BLACK) else None
            entry["configured"] = device is not None
            entry["device_id"] = device.id if device is not None else None
            if node.description is not None:
                entry["io"] = {
                    "inputs": len(node.description.inputs),
                    "outputs": len(node.description.outputs),
                    "covers": len(node.description.covers),
                    "own_network": node.description.own_network,
                }
            entry["online"] = (
                bool(node.reported_online) if node.kind is NodeKind.EDGE_INPUT4 else node.is_online
            )
            entry["mismatch"] = self._mismatch(node)
            view.append(entry)
        return sorted(view, key=lambda e: e["node_id"])

    def _publish_module_online(self, node: BoneIOCANNode, online: bool) -> None:
        """Tell Home Assistant (and the device) whether a module is reachable."""
        node.reported_online = online
        device = self._module_device(node)
        if device is not None:
            device.set_online(online)
        if self._manager is None or not node.serial:
            return
        if not online:
            _LOGGER.warning("%s %s (node %d) went silent", node.kind.value, node.serial, node.node_id)
        self._published_offline.discard(node.serial)
        # Only a configured module has entities that read it; an unknown one
        # would leave a retained message nothing uses.
        if device is not None:
            self._publish_availability(node.serial, online)

    def _publish_availability(self, serial: str, online: bool) -> None:
        if self._manager is None:
            return
        try:
            self._manager.message_bus.send_message(
                topic=f"{self._manager.config_helper.topic_prefix}/can/{serial}/state",
                payload="online" if online else "offline",
                retain=True,
            )
        except Exception as e:
            _LOGGER.error("Failed to publish CAN device availability: %s", e)

    def _check_module_availability(self, now: float) -> None:
        """Online while heartbeats come: within 3 periods, at least 5 s (period 0: always).

        ``now`` is monotonic (:meth:`_now`). A configured module not seen since
        start is published offline once the start grace is over - its retained
        "online" may be left from before.
        """
        seen: set[str] = set()
        for node in self._nodes.values():
            if node.kind not in (NodeKind.EDGE_INPUT4, NodeKind.BLACK) or not node.serial:
                continue
            seen.add(node.serial)
            if not node.heartbeat_ms:
                online = True
            elif node.last_seen is None:
                continue
            else:
                online = now - node.last_seen < max(3 * node.heartbeat_ms / 1000, 5.0)
            if online != node.reported_online:
                self._publish_module_online(node, online)
        if self._manager is None or now - self._started_at < self.MODULE_GRACE_SECONDS:
            return
        from boneio.core.remote.can import CANInputDevice

        for device in self._manager.remote_devices.get_all_devices().values():
            serial = f"{device.serial:08x}" if isinstance(device, CANInputDevice) else None
            if serial and serial not in seen and serial not in self._published_offline:
                self._published_offline.add(serial)
                device.set_online(False)
                self._publish_availability(serial, False)

    def _on_other_lss_master(self) -> None:
        """An LSS request this controller did not send: another master on the bus.

        Our own frames never come back on the socket, and only an LSS master
        sends on 0x7E5. Two masters number modules against each other and
        take each other's SDO answers - one of them must be a slave.
        """
        if not self.handles_modules:
            return  # a slave expects a master
        now = self._now()
        self._other_master_seen_at = now
        if self._other_master_warned_at is None or now - self._other_master_warned_at >= self.OTHER_MASTER_WARN_SECONDS:
            self._other_master_warned_at = now
            self._record("other_master")
            _LOGGER.warning(
                "Another CAN master is on this bus (LSS requests this controller did not send). "
                "One master per bus: set the other controller's CAN mode to slave."
            )

    @property
    def other_master(self) -> bool:
        """Whether another master was heard lately (see :meth:`_on_other_lss_master`)."""
        seen = self._other_master_seen_at
        return seen is not None and self._now() - seen < self.OTHER_MASTER_SHOWN_SECONDS

    def _current_input_states(self) -> int:
        """Slave: the binary sensors that are on now, bit 0 = IN_01."""
        bits = 0
        if self._manager is None:
            return bits
        for input_ in self._manager.inputs.get_inputs_list():
            number = _input_number(getattr(input_, "boneio_input", "") or "")
            if number is not None and input_.input_type == INPUT_SENSOR and input_.is_active:
                bits |= 1 << (number - 1)
        return bits

    def _on_input_event(self, event: Any) -> None:
        """Slave: send an input's click or state to the master (TPDO2).

        Click types without a code (sequences such as double_then_long) stay
        on this Black.
        """
        if self._manager is None or self._client is None:
            return
        input_ = self._manager.inputs.get_all_inputs().get(event.entity_id)
        number = _input_number(getattr(input_, "boneio_input", "") or "") if input_ is not None else None
        code = BLACK_INPUT_CODES.get(str(event.click_type))
        if number is None or code is None:
            return
        if code in (0, 1):
            # From every input, not this one's bit: an input that published
            # its first state before this listener existed is caught up too.
            self._input_states = self._current_input_states()
            self._client.set_input_states(self._input_states)
        self._input_seq = (self._input_seq + 1) & 0xFF
        flags = BLACK_INPUT_PUBLISH_ONLY if event.publish_only else 0
        if event.click_type == LONG:
            if event.began is not None and self._held.get(number) == event.began:
                flags |= BLACK_INPUT_GOES_ON
            self._held[number] = event.began
        task = asyncio.create_task(self._client.send_pdo(2, bytes([number, code, self._input_seq, flags])))
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    def _black_input_frame(self, node: BoneIOCANNode, data: bytes) -> None:
        """Master: a slave Black's input click or state (TPDO2, 4 bytes)."""
        number, code, seq, flags = data
        if seq == node.last_seq:
            return  # the same frame received twice
        lost = 0 if node.last_seq is None else (seq - node.last_seq - 1) & 0xFF
        if lost:
            node.lost_events += lost
            _LOGGER.warning("CAN: lost %d input frame(s) from Black %s", lost, node.serial)
        node.last_seq = seq
        if not 1 <= number <= 64:
            return
        if code in (0, 1):
            if node.input_states is not None:
                node.input_states[number - 1] = code
        # Before the device: a hold goes on also while a reload replaces that.
        press = self._black_press(node, number, code, goes_on=bool(flags & BLACK_INPUT_GOES_ON))
        device = self._module_device(node)
        if device is None:
            return
        if device.node_id != node.node_id:
            device.bind(node.node_id)
            device.set_online(True)
        if code in (0, 1):
            device.feed_state(number, bool(code), publish_only=bool(flags & BLACK_INPUT_PUBLISH_ONLY))
        else:
            device.feed_event(number, code, press)

    def _black_press(self, node: BoneIOCANNode, number: int, code: int, goes_on: bool) -> int | None:
        """The number of the press a ``long`` of a slave Black reports, the same in each report of one hold."""
        if code != BLACK_INPUT_CODES["long"]:
            return None
        held = node.holds.get(number)
        at = self._client.frame_at if self._client is not None else self._now()
        marked = held is not None and held[2]
        # Since this input's last report, whichever input's frame showed them missing.
        lost = node.lost_events - held[3] if held is not None else 0
        if goes_on:
            limit = LOST_FIRST if lost else LONGEST_HOLD
        elif marked:
            limit = 0.0
        else:
            limit = HOLD_GAP + min(LONG_REPORT * lost, LOST_REPORTS)
        if held is not None and at - held[1] < limit:
            press = held[0]
        else:
            press = next(_presses)
        node.holds[number] = (press, at, goes_on, node.lost_events)
        return press

    def _module_frame(self, node: BoneIOCANNode, cob_id: int, data: bytes) -> None:
        """TPDO1 (input states) or TPDO2 (click event) of an Edge Input 4."""
        device = self._module_device(node)
        if device is not None and device.node_id != node.node_id:
            # Configured (or reloaded) after the module was recognised.
            device.bind(node.node_id)
            device.set_online(True)
        # A module sends exactly 4 (TPDO1) and 3 (TPDO2) bytes; a Black's
        # output state is 8. Anything else on this node-id is not the module.
        if cob_id <= 0x1FF:
            if len(data) != 4:
                return
            node.input_states = list(data[:4])
            if device is not None:
                device.feed_states(node.input_states, publish_only=False)
            return
        if len(data) != 3:
            return
        input_no, code, seq = data[0], data[1], data[2]
        if seq == node.last_seq:
            return  # the same frame received twice
        if node.last_seq is not None:
            lost = (seq - node.last_seq - 1) & 0xFF
            if lost:
                node.lost_events += lost
                _LOGGER.warning("CAN: lost %d event(s) from module %s", lost, node.serial)
        node.last_seq = seq
        if device is not None and 1 <= input_no <= 4:
            device.feed_event(input_no, code)

    async def _execute_local_output_command(self, output_index: int, state: int, brightness: int = 0) -> None:
        """Execute output command locally (slave receiving RPDO from master).

        Finds the output by its place in the board's output list (see
        :meth:`_can_outputs`) and sets it.

        Args:
            output_index: Output index (0-47).
            state: 0 off, 1 on, 2 toggle.
            brightness: With "on", a dimmable output's brightness (1-255);
                0 turns it on as a switch does.
        """
        if self._manager is None:
            return

        try:
            found = self._can_outputs().get(output_index)
            if found is None:
                _LOGGER.warning("CAN command for output %d: no output on that board terminal", output_index)
                return
            output = found[1]
            if getattr(output, "output_type", None) in ("cover", "none"):
                # A cover's relay moves only through the cover: its timing and
                # interlock, never both directions at once.
                _LOGGER.warning("CAN command for output %d refused: it drives a cover", output_index)
                return
            if state > OUTPUT_TOGGLE:
                _LOGGER.warning("CAN command for output %d: unknown state %d", output_index, state)
                return
            if state == 1 and brightness and getattr(output, "output_type", None) == LED:
                if not output.check_interlock():
                    _LOGGER.warning("CAN brightness for output %d refused: interlock", output_index)
                    return
                output.set_brightness(round(brightness * 257))
                await output.async_send_state()  # setting brightness sends no state of itself
            elif state == OUTPUT_TOGGLE:
                await output.async_toggle()
            elif state == 1:
                await output.async_turn_on()
            else:
                await output.async_turn_off()
            _LOGGER.info(
                "Executed CAN command: output[%d]=%s -> %s",
                output_index,
                output.name if hasattr(output, "name") else str(output_index),
                ("OFF", "ON", "TOGGLE")[state],
            )
        except Exception as e:
            _LOGGER.error("Failed to execute local output command: %s", e)

    # ------------------------------------------------- slave's description

    def _describe(self) -> SlaveDescription:
        """Slave: its outputs, covers and inputs, as the master is to see them."""
        if self._manager is None:
            return SlaveDescription(own_network=bool(self._config.get("own_network")))
        outputs: list[DescribedOutput] = []
        relay_index: dict[str, int] = {}
        for index, (output_id, output) in self._can_outputs().items():
            relay_index[output_id] = index
            kind = str(getattr(output, "output_type", "switch") or "switch").lower()
            if kind in ("cover", "none"):
                continue
            outputs.append(DescribedOutput(index, output_id, str(getattr(output, "name", output_id)), kind))
        covers = [
            DescribedCover(index, cover_id, str(getattr(cover, "name", cover_id)),
                           getattr(cover, "device_class", None), hasattr(cover, "tilt_position"))
            for index, (cover_id, cover) in self._can_covers(relay_index).items()
        ]
        inputs: list[DescribedInput] = []
        for input_ in self._manager.inputs.get_inputs_list():
            number = _input_number(getattr(input_, "boneio_input", "") or "")
            if number is None:
                continue
            inputs.append(DescribedInput(number, input_.id, str(input_.name),
                                         "binary_sensor" if input_.input_type == INPUT_SENSOR else "event",
                                         input_.device_class))
        return SlaveDescription(bool(self._config.get("own_network")), tuple(outputs), tuple(covers), tuple(inputs))

    def _update_description(self) -> None:
        """Slave: put the description in 0x2120 if it changed, and tell the master (TPDO4)."""
        self._described_at = self._now()
        if self._client is None:
            return
        try:
            raw = self._describe().to_bytes()
        except Exception as e:
            if str(e) != self._description_error:  # every 5 s otherwise
                _LOGGER.error("Could not describe this slave's outputs and inputs for CAN: %s", e)
            self._description_error = str(e)
            return
        self._description_error = None
        crc = description_crc(raw)
        if crc == self._description_crc:
            return
        self._description_crc = crc
        self._client.set_description(raw, crc)
        task = asyncio.create_task(self._client.send_pdo(4, crc.to_bytes(4, "little")))
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _read_description(self, node: BoneIOCANNode) -> None:
        """Master: read a slave Black's description and output states (under the bus lock)."""
        assert self._client is not None
        try:
            crc = await self._read_u32(node.node_id, DESCRIPTION_CRC, 0)
            raw = await self._client.sdo_upload(node.node_id, DESCRIPTION, 0, timeout=self.CLASSIFY_SDO_TIMEOUT)
        except canopen.SdoAbortedError:
            node.description, node.description_crc = None, None  # a Black from before it said
            return
        try:
            node.description = SlaveDescription.from_bytes(raw)
        except ValueError as err:
            _LOGGER.warning("Black %s sent a description this controller does not read (%s)", node.serial, err)
            node.description = None
        node.description_crc = crc
        if node.description is None:
            return
        try:
            bits = await self._read_u32(node.node_id, BLACK_OUTPUT_STATES, 1)
            bits |= await self._read_u32(node.node_id, BLACK_OUTPUT_STATES, 2) << 32
        except canopen.SdoAbortedError:
            return
        node.outputs = {o.index: bits >> o.index & 1 for o in node.description.outputs}
        if any(o.type == LED for o in node.description.outputs):
            try:
                raw = await self._client.sdo_upload(node.node_id, BLACK_OUTPUT_BRIGHTNESS, 0,
                                                    timeout=self.CLASSIFY_SDO_TIMEOUT)
                node.brightness = {raw[i]: raw[i + 1] for i in range(0, len(raw) - 1, 2)}
            except canopen.SdoAbortedError:
                pass  # a Black from before it said: known from its next change
        if node.description.covers:
            try:
                raw = await self._client.sdo_upload(node.node_id, BLACK_COVER_STATES, 0,
                                                    timeout=self.CLASSIFY_SDO_TIMEOUT)
            except canopen.SdoAbortedError:
                return
            node.covers = {raw[i]: (raw[i + 1], raw[i + 2], raw[i + 3]) for i in range(0, len(raw) - 3, 4)}

    def _on_description_crc(self, node_id: int, data: bytes) -> None:
        """Master: a slave says its description is now this CRC (TPDO4) - read it if new."""
        node = self._nodes.get(node_id)
        if node is None or node.kind is not NodeKind.BLACK or len(data) < 4:
            return
        if int.from_bytes(data[:4], "little") == node.description_crc:
            return
        task = asyncio.create_task(self._refresh_description(node))
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _refresh_description(self, node: BoneIOCANNode) -> None:
        try:
            async with self._bus_lock:
                if self._client is None:
                    return
                await self._read_description(node)
        except (TimeoutError, canopen.SdoCommunicationError, ConnectionError, RuntimeError) as err:
            _LOGGER.warning("Could not read the new description of Black %s: %s", node.serial, err)
            return
        self._description_changed(node)

    def _description_changed(self, node: BoneIOCANNode) -> None:
        """Master: a slave's description was read again - keep it, and update its device and entities."""
        if not self._keep_description(node):
            return
        device = self._module_device(node)
        if device is not None:
            device.description = node.description
            self._publish_slave(device, node)

    def _keep_description(self, node: BoneIOCANNode) -> bool:
        """Master: log a slave's description and keep it, for a start without the slave."""
        if self._manager is None or not node.serial or node.description is None:
            return False
        _LOGGER.info(
            "Black %s (node %d): %d output(s), %d cover(s), %d input(s)%s",
            node.serial, node.node_id, len(node.description.outputs), len(node.description.covers),
            len(node.description.inputs), ", own network" if node.description.own_network else "",
        )
        stored = node.description.to_dict()
        # The state file is on the SD card: written only when the slave changed.
        if self._manager.state_manager.get("can_description", node.serial) != stored:
            self._manager.state_manager.save_attribute("can_description", node.serial, stored)
        return True

    def republish_slave_states(self) -> None:
        """Master: the slaves' output and cover states again - the broker may have lost its retained ones."""
        for node in self._nodes.values():
            if node.kind is NodeKind.BLACK and node.configured_device:
                device = self._module_device(node)
                if device is not None:
                    self._publish_slave_states(device, node)

    def _slave_output_state(self, node: BoneIOCANNode, index: int, state: int) -> None:
        """Master: a slave's output changed - to its Home Assistant entity, by the slave's id."""
        if self.slave_entities is None or node.description is None:
            return
        device = self._module_device(node)
        output = next((o for o in node.description.outputs if o.index == index), None)
        if device is not None and output is not None:
            self.slave_entities.output_state(device.id, output.id, bool(state), self._known_brightness(node, output))

    @staticmethod
    def _known_brightness(node: BoneIOCANNode, output: Any) -> int | None:
        """A dimmable output's brightness, once the slave reported it."""
        return node.brightness.get(output.index) if output.type == LED else None

    async def ha_command(self, key: str, command: str, message: str) -> None:
        """Master: Home Assistant switched a slave's output (``<prefix>/cmd/can_output/<key>/set``,
        ``/set_brightness`` for a dimmable one)."""
        if self.slave_entities is None or self._manager is None or command not in ("set", "set_brightness"):
            return
        target = self.slave_entities.keys.get(key)
        if target is None:
            _LOGGER.debug("No slave entity %s", key)
            return
        device_id, _, output_id = target
        device = self._manager.remote_devices.get_device(device_id)
        if device is None:
            return
        if command == "set":
            await device.control_output(output_id, message)
            return
        try:
            # Home Assistant's scale is the local LED's, 0-65535; CAN carries 0-255.
            wanted = int(message)
            # The lowest steps of HA's scale round to 0 - dim, not off.
            value = max(1, min(255, round(wanted / 257))) if wanted > 0 else 0
        except ValueError:
            _LOGGER.warning("Invalid brightness '%s' for %s", message, key)
            return
        await device.set_brightness(output_id, value)

    def _can_covers(self, relay_index: dict[str, int] | None = None) -> dict[int, tuple[str, Any]]:
        """Slave: covers by CAN number - that of their open relay, so it stays when covers are added."""
        if self._manager is None:
            return {}
        if relay_index is None:
            relay_index = {output_id: index for index, (output_id, _) in self._can_outputs().items()}
        found: dict[int, tuple[str, Any]] = {}
        for cover_id, cover in self._manager.covers.get_all_covers().items():
            relay = getattr(getattr(cover, "_open_relay", None), "id", None)
            if relay in relay_index:  # a relay on no board terminal has no CAN number
                found[relay_index[relay]] = (cover_id, cover)
        return found

    @staticmethod
    def _cover_frame(index: int, cover: Any) -> bytes:
        """[cover, operation, position, tilt] of a cover, as TPDO3 and 0x2113 carry it."""
        operation = {"opening": COVER_OPENING, "closing": COVER_CLOSING}.get(
            str(getattr(cover, "current_operation", "")).lower(), COVER_IDLE
        )
        tilt = getattr(cover, "tilt_position", None)
        return bytes([
            index & 0xFF,
            operation,
            max(0, min(100, int(getattr(cover, "position", 0) or 0))),
            NO_TILT if tilt is None else max(0, min(100, int(tilt))),
        ])

    def _cover_states(self) -> bytes:
        return b"".join(self._cover_frame(index, cover) for index, (_, cover) in sorted(self._can_covers().items()))

    def _send_all_cover_states(self) -> None:
        """Slave: every cover's state in 0x2113 and TPDO3, once (at start).

        A cover that cannot say where it is must not keep CAN down: the
        outputs and inputs work without it, and its next move sends it.
        """
        if self._client is None:
            return
        try:
            covers = self._can_covers()
            self._client.set_cover_states(self._cover_states())
            frames = [self._cover_frame(index, cover) for index, (_, cover) in covers.items()]
        except Exception as e:
            _LOGGER.error("Could not send the covers' states over CAN: %s", e)
            return
        for frame in frames:
            self._send_tpdo(3, frame)

    def _on_cover_event(self, event: Any) -> None:
        """Slave: a cover moved or stopped - its state to the master (TPDO3) and 0x2113."""
        if self._client is None:
            return
        found = next(((i, c) for i, (cid, c) in self._can_covers().items() if cid == event.entity_id), None)
        if found is None:
            return
        self._client.set_cover_states(self._cover_states())
        self._send_tpdo(3, self._cover_frame(*found))

    def _send_tpdo(self, number: int, data: bytes) -> None:
        if self._client is None:
            return
        task = asyncio.create_task(self._client.send_pdo(number, data))
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _execute_local_cover_command(self, cover_index: int, command: int, value: int) -> None:
        """Slave: the master's cover command (RPDO2), through the cover - its timing and interlock."""
        from boneio.const import cover_actions, filter_cover_extra_data

        found = self._can_covers().get(cover_index)
        if found is None or command >= len(COVER_COMMANDS):
            _LOGGER.warning("CAN cover command %d for cover %d: no such cover or command", command, cover_index)
            return
        cover_id, cover = found
        method = cover_actions[COVER_COMMANDS[command]]
        if not hasattr(cover, method):
            _LOGGER.warning("CAN cover command %s: cover %s cannot do it", COVER_COMMANDS[command], cover_id)
            return
        kwargs = filter_cover_extra_data(
            method, {"position": value, "tilt_position": value, "always_open_till": value, "tilt_step": value}
        )
        _LOGGER.info("Executing CAN cover command: %s %s %s", cover_id, COVER_COMMANDS[command], kwargs or "")
        try:
            await getattr(cover, method)(**kwargs)
        except Exception as e:
            _LOGGER.error("Failed to execute CAN cover command on %s: %s", cover_id, e)

    async def send_cover_command_to_node(self, target_node_id: int, cover_index: int, command: int,
                                         value: int = 0) -> bool:
        if not self.is_connected or self._client is None:
            return False
        return await self._client.send_cover_command(target_node_id, cover_index, command, value)

    def _slave_cover_state(self, node: BoneIOCANNode, index: int) -> None:
        """Master: a slave's cover moved - to remote covers on it and its Home Assistant entity."""
        if node.description is None or index not in node.covers:
            return
        device = self._module_device(node)
        cover = next((c for c in node.description.covers if c.index == index), None)
        if device is None or cover is None:
            return
        device.feed_cover(cover.id, *node.covers[index])
        if self.slave_entities is not None:
            self.slave_entities.cover_state(device.id, cover.id, *node.covers[index])

    async def ha_cover_command(self, key: str, command: str, message: str) -> None:
        """Master: Home Assistant moved a slave's cover (``<prefix>/cmd/can_cover/<key>/set|pos|tilt``)."""
        if self.slave_entities is None or self._manager is None:
            return
        target = self.slave_entities.keys.get(key)
        device = self._manager.remote_devices.get_device(target[0]) if target is not None else None
        if device is None or target is None:
            return
        try:
            if command == "set":
                name, step = split_cover_action(message)
                if step is None:
                    await device.control_cover(target[2], message.upper())
                else:
                    await device.control_cover(target[2], name.upper(), tilt_step=step)
            elif command == "pos":
                await device.control_cover(target[2], "SET_POSITION", position=int(float(message)))
            elif command == "tilt":
                await device.control_cover(target[2], "TILT", tilt_position=int(float(message)))
        except ValueError:
            _LOGGER.warning("Cover command %s for %s: not a number (%s)", command, key, message)

    def _store_output_states(self) -> None:
        """Slave: output states (0x2112) and LED brightness (0x2114), for a master that starts later."""
        assert self._client is not None
        self._client.set_output_states(self._current_output_states())
        self._client.set_output_brightness(bytes(
            b for index, (_, output) in sorted(self._can_outputs().items())
            if getattr(output, "output_type", None) == LED for b in (index, self._brightness(output))
        ))

    def _current_output_states(self) -> int:
        """Slave: outputs that are on, bit n = CAN index n."""
        bits = 0
        for index, (_, output) in self._can_outputs().items():
            if getattr(output, "state", None) == "ON":
                bits |= 1 << index
        return bits

    def to_dict(self) -> dict[str, Any]:
        """Get manager status as dictionary.

        Returns:
            Dictionary with manager status.
        """
        return {
            "enabled": self._enabled,
            "connected": self.is_connected,
            "channel": self._channel,
            "bitrate": self._bitrate,
            "node_id": self._node_id,
            "mode": self._mode,
            "other_master": self.other_master,
            "nodes": [node.to_dict() for node in self._nodes.values()],
        }
