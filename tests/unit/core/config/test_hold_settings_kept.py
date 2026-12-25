"""What the panel sets for a long press is there after a start too, not only until one."""

from __future__ import annotations

import pytest

from boneio.core.config.yaml_util import load_config_from_string

HEAD = "boneio: {name: black, device_type: 32x10a, version: '1.1'}\n"
LONG = "{action: output, boneio_output: lamp, min_duration: %s, max_duration: 6000}"


@pytest.mark.parametrize("written", ["3000", "3s"])
@pytest.mark.parametrize(("section", "entry"), [
    ("event", "{id: btn, boneio_input: in_01, actions: {long: [%s]}}"),
    ("remote_inputs", "{id: btn, remote_source: mqtt, device_id: peer, input_id: in_01, mode: event, actions: {long: [%s]}}"),
])
def test_a_hold_time_of_an_action_is_kept(section, entry, written):
    config = load_config_from_string(f"{HEAD}{section}: [{entry % (LONG % written)}]")
    (action,) = config[section][0]["actions"]["long"]
    assert (action["min_duration"], action["max_duration"]) == (3000, 6000)


def test_the_sequences_a_remote_input_sends_are_kept():
    config = load_config_from_string(
        f"{HEAD}remote_inputs: [{{id: btn, remote_source: mqtt, device_id: peer, input_id: in_01, mode: event, "
        "mqtt_sequences: {double_then_long: true}}]"
    )
    assert config["remote_inputs"][0]["mqtt_sequences"]["double_then_long"] is True
