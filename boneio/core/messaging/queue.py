"""Bound the MQTT backlog when the broker is slow or unavailable."""

import asyncio
import logging
import time
from collections import deque

from boneio.models.mqtt import MQTTMessageSend

_LOGGER = logging.getLogger(__name__)


class UniqueQueue(asyncio.Queue[MQTTMessageSend]):
    """Preserve normal online delivery. Under pressure keep the newest retained state.

    Transient messages (including clicks and commands) remain FIFO while
    online. During an outage keep the original last-per-topic policy for
    newly submitted commands to avoid replaying a long series on reconnect.
    Publishers
    are synchronous, so at the hard limit reject new messages and report loss
    instead of blocking GPIO or raising QueueFull into the caller.
    """

    _queue: deque[MQTTMessageSend]

    def __init__(self, maxsize: int = 2048):
        super().__init__(maxsize=maxsize)
        self._threshold = min(128, maxsize // 2) if maxsize else 128
        self._connected = False
        self._states: dict[str, MQTTMessageSend] | None = {}
        self._offline: dict[str, MQTTMessageSend] = {}
        self.dropped = 0
        self._report_at = 0.0

    def _compact(self) -> None:
        # Keep the last occurrence in its original order relative to events.
        states: dict[str, MQTTMessageSend] = {}
        kept: deque[MQTTMessageSend] = deque()
        for item in reversed(self._queue):
            if item.retain:
                if item.topic in states:
                    self.task_done()
                    continue
                states[item.topic] = item
            kept.appendleft(item)
        self._queue = kept
        self._states = states

    def set_connected(self, state: bool) -> None:
        self._connected = state
        if state:
            self._offline.clear()
        if not state and self._states is None:
            self._compact()
        elif state and self.qsize() < self._threshold:
            self._states = None

    def put_nowait(self, item: MQTTMessageSend) -> None:
        if self._states is None and self.qsize() >= self._threshold:
            self._compact()
        index = self._states if item.retain else (None if self._connected else self._offline)
        old = index.get(item.topic) if index is not None else None
        if old is not None:
            self._queue.remove(old)
        if self.full():
            self.dropped += 1
            now = time.monotonic()
            if now >= self._report_at:
                _LOGGER.warning("MQTT backlog full (%d), dropped %d messages so far", self.qsize(), self.dropped)
                self._report_at = now + 60
            return
        super().put_nowait(item)
        if old is not None:
            self.task_done()
        if index is not None:
            index[item.topic] = item

    def _get(self) -> MQTTMessageSend:
        item = super()._get()
        if not item.retain and self._offline.get(item.topic) is item:
            del self._offline[item.topic]
        if self._states is not None:
            if item.retain:
                self._states.pop(item.topic, None)
            if self._connected and self.qsize() < self._threshold // 2:
                self._states = None
        return item
