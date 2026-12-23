"""A state waiting for the broker and the resend on connecting reach it once.

States sent while the broker is away wait in the publish queue, one per
topic. On connecting, the manager sends every state again, because a
restarted broker may have lost its retained messages. Both copies of the same
retained value used to reach the broker, about two seconds apart.
"""

from __future__ import annotations

import asyncio
from functools import partial
from unittest.mock import AsyncMock, MagicMock

import pytest

pytest.importorskip("aiomqtt", reason="aiomqtt not installed in test environment")

from boneio.core.manager.manager import Manager  # noqa: E402
from boneio.core.messaging.mqtt import MQTTClient  # noqa: E402

STATE_TOPIC = "boneio/blk0001/relay/out_01"


class _Connected:
    """An aiomqtt client that connects at once and never receives anything."""

    messages = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False


def _manager(mqtt: MQTTClient) -> MagicMock:
    """A manager whose connect callback is the real one, around a resend of one state."""
    manager = MagicMock()
    manager.resend_states = AsyncMock(
        side_effect=lambda: mqtt.send_message(topic=STATE_TOPIC, payload={"state": "ON"}, retain=True)
    )
    manager.inputs._remote_registrar.start = AsyncMock()
    manager.start_automations = AsyncMock()
    manager.reconnect_callback = partial(Manager.reconnect_callback, manager)
    return manager


async def test_a_state_queued_before_the_broker_and_resent_on_connect_is_published_once():
    helper = MagicMock()
    helper.ha_discovery = True
    mqtt = MQTTClient(host="localhost", config_helper=helper, port=1883)
    mqtt.asyncio_client = _Connected()
    mqtt.publish = AsyncMock()
    mqtt.subscribe = AsyncMock()
    mqtt.handle_messages = AsyncMock()
    manager = _manager(mqtt)

    # Sent at start-up, before the broker answered.
    mqtt.send_message(topic=STATE_TOPIC, payload={"state": "ON"}, retain=True)

    session = asyncio.create_task(mqtt._subscribe_manager(manager))
    for _ in range(50):
        await asyncio.sleep(0)
    session.cancel()
    with pytest.raises(asyncio.CancelledError):
        await session

    manager.resend_states.assert_awaited_once()
    published = [c.kwargs["topic"] for c in mqtt.publish.await_args_list]
    assert published.count(STATE_TOPIC) == 1


def _discovery_client():
    helper = MagicMock()
    helper.ha_discovery = True
    helper.ha_discovery_prefix = "ha"
    helper.ha_types = ["light", "switch"]
    helper.serial_number = "local"
    helper.subscribe_topic = "local/cmd/#"
    mqtt = MQTTClient(host="localhost", config_helper=helper)
    mqtt.asyncio_client = _Connected()
    mqtt.publish = AsyncMock()
    mqtt.subscribe = AsyncMock()
    mqtt.handle_messages = AsyncMock()
    return mqtt


async def test_only_cleanup_waits_for_the_discovery_cache():
    mqtt = _discovery_client()
    await mqtt.subscribe_and_listen("peer/in", AsyncMock())
    session = asyncio.create_task(mqtt._subscribe_manager(_manager(mqtt)))
    try:
        await asyncio.wait_for(mqtt.wait_until_subscribed(), 1)
        topics = mqtt.subscribe.await_args.kwargs["topics"]
        assert {"peer/in", "local/cmd/#", "homeassistant/status"} <= set(topics)
        assert not set(topics).intersection(mqtt._discovery_topics)
        mqtt.release_discovery_cleanup()
        mqtt.release_discovery_cleanup()
        for _ in range(5):
            await asyncio.sleep(0)
        assert mqtt.subscribe.await_count == 2
        assert mqtt.subscribe.await_args.kwargs["topics"] == ["ha/light/local/#", "ha/switch/local/#"]
    finally:
        session.cancel()
        await asyncio.gather(session, return_exceptions=True)


async def test_disconnect_cancels_pending_cleanup_and_next_session_subscribes_once():
    mqtt = _discovery_client()
    session = asyncio.create_task(mqtt._subscribe_manager(_manager(mqtt)))
    await asyncio.wait_for(mqtt.wait_until_subscribed(), 1)
    session.cancel()
    await asyncio.gather(session, return_exceptions=True)
    mqtt.release_discovery_cleanup()
    await asyncio.sleep(0)
    assert mqtt.subscribe.await_count == 1
    mqtt.subscribe.reset_mock()
    session = asyncio.create_task(mqtt._subscribe_manager(_manager(mqtt)))
    try:
        for _ in range(5):
            await asyncio.sleep(0)
        assert mqtt.subscribe.await_count == 1
        assert set(mqtt._discovery_topics) <= set(mqtt.subscribe.await_args.kwargs["topics"])
    finally:
        session.cancel()
        await asyncio.gather(session, return_exceptions=True)
