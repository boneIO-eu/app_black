"""Async updater base class for periodic updates."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from boneio.core.manager import Manager

from boneio.core.utils.timeperiod import TimePeriod

_LOGGER = logging.getLogger(__name__)

#: Seconds until an update that raised is tried again, and between two lines about it in the log.
RETRY_INTERVAL = 60.0

_now = time.monotonic


class AsyncUpdater:
    """Base class for components that need periodic async updates.

    Classes inheriting from AsyncUpdater MUST implement ONE of:
    - async_update(timestamp: float) -> float | None  (for async operations)
    - update(timestamp: float) -> float | None        (for sync operations)

    The update method should return an optional update interval in seconds,
    or None to use the default interval.

    Implementation is validated at initialization time.
    """

    # Set by stop_updates(); the refresh loop then returns.
    _stopped = False
    # Where updates have raised since one last worked, and when the log was told.
    _faults: frozenset[tuple] = frozenset()
    _fault_told = 0.0

    def __init__(
        self,
        manager: Manager,
        update_interval: TimePeriod,
        initial_delay: TimePeriod | None = None,
        **kwargs,
    ):
        """Initialize async updater.

        Args:
            manager: Manager instance to register the update task
            update_interval: Time period between updates
            initial_delay: Optional delay before the *first* update. Without it
                the refresh loop fires immediately, which puts the component on
                the application's startup critical path. Use this for anything
                that is not needed for the controller to serve I/O — network
                calls in particular.
            **kwargs: Additional arguments (passed to parent classes)

        Raises:
            NotImplementedError: If neither async_update nor update is implemented
            AttributeError: If subclass doesn't have 'id' attribute
        """
        # Validate that subclass has 'id' attribute
        if not hasattr(self, "id"):
            raise AttributeError(
                f"{self.__class__.__name__} must have 'id' attribute before calling AsyncUpdater.__init__"
            )

        # Validate that subclass implements at least one update method
        has_async_update = (
            hasattr(self, "async_update")
            and callable(self.async_update)
            and self.__class__.async_update is not AsyncUpdater.async_update
        )
        has_sync_update = (
            hasattr(self, "update") and callable(self.update) and self.__class__.update is not AsyncUpdater.update
        )

        if not (has_async_update or has_sync_update):
            raise NotImplementedError(
                f"{self.__class__.__name__} must implement either "
                "'async_update(timestamp)' or 'update(timestamp)' method"
            )

        self.manager = manager
        self._update_interval = update_interval or TimePeriod(seconds=60)
        self._initial_delay = initial_delay
        self._wakeup_event = asyncio.Event()  # Event to wake up from sleep early
        self._requested_update_interval: float | None = None  # Custom interval for next update
        self.manager.append_task(coro=self._refresh, name=self.id)  # type: ignore[attr-defined]
        self._timestamp = time.time()

        # Log which update method will be used
        update_type = "async" if has_async_update else "sync"
        _LOGGER.debug(f"{self.__class__.__name__} initialized with {update_type} update method")

    async def async_update(self, timestamp: float) -> float | None:
        """Perform async update operation.

        Override this method in subclasses that need async operations.
        Do NOT call super().async_update() in your implementation.

        Args:
            timestamp: Current timestamp

        Returns:
            Optional custom update interval in seconds, or None for default
        """
        # This is a placeholder that should be overridden
        # If not overridden, _refresh will use update() instead
        return None

    def update(self, timestamp: float) -> float | None:
        """Perform sync update operation.

        Override this method in subclasses that don't need async operations.
        Do NOT call super().update() in your implementation.

        Args:
            timestamp: Current timestamp

        Returns:
            Optional custom update interval in seconds, or None for default
        """
        # This is a placeholder that should be overridden
        # If not overridden, _refresh will use async_update() instead
        return None

    def _tell_fault(self, err: Exception) -> None:
        """Log an update that raised: in full the first time it does so there, then in a line a minute at most."""
        trace = err.__traceback__
        while trace is not None and trace.tb_next is not None:
            trace = trace.tb_next
        fault = (type(err), trace and (trace.tb_frame.f_code, trace.tb_lineno))
        if fault not in self._faults:
            self._faults |= {fault}
            _LOGGER.error("%s: update failed, next try in %ds: %s", getattr(self, "id", "unknown"), RETRY_INTERVAL, err,
                          exc_info=err)
        elif _now() - self._fault_told >= RETRY_INTERVAL:
            _LOGGER.error("%s: update still fails: %s: %s", getattr(self, "id", "unknown"), type(err).__name__, err)
        else:
            return
        self._fault_told = _now()

    def update_failed(self, timestamp: float) -> None:
        """Called when an update raised; a sensor says here that it has no value."""

    async def _refresh(self) -> None:
        """Internal refresh loop that calls the appropriate update method."""
        try:
            # Determine which update method to use (check once, not every loop)
            use_async = self.__class__.async_update is not AsyncUpdater.async_update

            # Optional delay before the first update. Components that only
            # report status (rather than drive hardware) use this so they do not
            # compete with startup. Interruptible via request_update(), so an
            # explicit refresh from the WebUI is still immediate.
            if self._initial_delay is not None:
                delay = self._initial_delay.total_in_seconds
                if delay > 0:
                    _LOGGER.debug(
                        "%s: deferring first update by %ss",
                        getattr(self, "id", "unknown"),
                        delay,
                    )
                    try:
                        await asyncio.wait_for(self._wakeup_event.wait(), timeout=delay)
                        self._wakeup_event.clear()
                    except TimeoutError:
                        pass

            while not self._stopped:
                timestamp = time.time()
                try:
                    if use_async:
                        # Use async_update (preferred)
                        update_interval = (
                            await self.async_update(timestamp=timestamp) or self._update_interval.total_in_seconds
                        )
                    else:
                        # Use sync update (fallback)
                        update_interval = self.update(timestamp=timestamp) or self._update_interval.total_in_seconds
                except Exception as err:
                    # The task may sit in the runner's main gather, where one
                    # that raises ends the program.
                    update_interval = RETRY_INTERVAL
                    self._tell_fault(err)
                    with contextlib.suppress(Exception):
                        self.update_failed(timestamp)
                else:
                    if self._faults:
                        self._faults = frozenset()
                        _LOGGER.info("%s: updates work again", getattr(self, "id", "unknown"))
                # Sleep until update_interval expires OR wakeup event is triggered
                try:
                    await asyncio.wait_for(self._wakeup_event.wait(), timeout=update_interval)
                    # Event was triggered - wake up early
                    self._wakeup_event.clear()
                    _LOGGER.debug(f"{getattr(self, 'id', 'unknown')}: Woken up early from sleep")
                    if self._stopped:
                        return

                    # Check if custom delay was requested before update
                    if self._requested_update_interval is not None:
                        delay = self._requested_update_interval
                        self._requested_update_interval = None
                        _LOGGER.debug(f"{getattr(self, 'id', 'unknown')}: Waiting {delay}s before update")
                        await asyncio.sleep(delay)
                except TimeoutError:
                    # Normal timeout - continue to update
                    pass

        except asyncio.CancelledError:
            raise

    def stop_updates(self) -> None:
        """End the refresh loop after the update in progress, if any.

        The task returns instead of being cancelled: it may sit in the
        runner's main gather, where a cancelled member would end the program.
        """
        self._stopped = True
        self._wakeup_event.set()

    def request_update(self, seconds: float = 0) -> None:
        """Request update after specified seconds by waking up from sleep.

        This method triggers the wakeup event, causing the refresh loop
        to exit from asyncio.sleep early and perform an update after the
        specified delay.

        Args:
            seconds: Delay in seconds before next update.
                    0 = immediate update (default)
                    > 0 = update after specified seconds
        """
        self._requested_update_interval = seconds
        self._wakeup_event.set()
        if seconds == 0:
            _LOGGER.debug(f"{getattr(self, 'id', 'unknown')}: Immediate update requested")
        else:
            _LOGGER.debug(f"{getattr(self, 'id', 'unknown')}: Update requested in {seconds} seconds")

    @property
    def last_timestamp(self) -> float:
        """Get the timestamp of the last update."""
        return self._timestamp
