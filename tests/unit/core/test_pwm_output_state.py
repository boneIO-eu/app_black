"""A LED (PCA9685) output's state carries its brightness, as its Home Assistant light reads it."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from boneio.components.output.pca import PWMOutput


async def test_a_leds_state_carries_its_brightness():
    bus = MagicMock()
    led = PWMOutput(pin=0, pca=SimpleNamespace(channels={0: SimpleNamespace(duty_cycle=0)}),
                    percentage_default_brightness=1, output_type="led", id="strip", event_bus=MagicMock(),
                    message_bus=bus, topic_prefix="boneio/test")
    led.set_brightness(30000)
    await led.async_send_state()
    assert bus.send_message.call_args.kwargs["payload"] == {"brightness": 30000, "state": "ON"}
