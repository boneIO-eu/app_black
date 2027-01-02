"""Reading the Home Assistant package a Ropam NeoGSM-IP-64 panel's program writes.

The fixture has the shape of a real file (a package named after the panel,
lines with the JSON template Ropam writes, outputs, one analogue sensor) with
made-up names.
"""

from __future__ import annotations

import pytest

from boneio.core.remote.ropam_import import MAX_SIZE, RopamFileError, parse

TEMPLATE = "{%if value_json.tmp == 1 or value_json.val == 1%} 1 {%-else%} 0 {%-endif%}"
AVAILABILITY = """\
             availability:
               - topic: "n64/c4/stat"
                 payload_available: "online"
                 payload_not_available: "offline"
"""


def _line(name: str, n: int) -> str:
    return f"""\
           - name: "{name}"
             state_topic: "n64/c4/in{n}"
             payload_on: "1"
             payload_off: "0"
             qos: 0
             device_class: opening
             value_template: "{TEMPLATE}"
{AVAILABILITY}"""


def _output(name: str, n: int) -> str:
    return f"""\
           - name: "{name}"
             state_topic: "n64/c4/out{n}"
             command_topic: "n64/c4/cmd/out/{n}"
             payload_on: "1"
             payload_off: "0"
             state_on: "1"
             state_off: "0"
             optimistic: false
{AVAILABILITY}"""


FILE = (
    "neogsm64ipc4:\n    default_config:\n    mqtt:\n        binary_sensor:\n"
    + _line("PIR Pracownia", 2)
    + _line("Okno Spiżarnia", 3)
    + _line("Drzwi Taras", 4)
    + _line("Brama Wjazdowa", 5)
    + _line("Czujka Dymu Strych", 6)
    + _line("Zalanie Pralnia", 7)
    + _line("Magazyn", 8)
    + _line("Żaluzje Zewn.", 9)
    + "        switch:\n"
    + _output("Syrena Ogród", 1)
    + "        sensor:\n"
    + '           - name: ""\n             state_topic: "n64/c4/ai1"\n'
    + '             value_template: "{{ value_json.val}}"\n             unit_of_measurement: "mV"\n'
)


def test_lines_outputs_and_skipped_sensors_are_read():
    panel, found, skipped = parse(FILE)
    assert panel == "c4"
    assert skipped == {"sensor": 1}
    assert found[0] == {
        "kind": "binary_sensor", "input_id": "in2", "name": "PIR Pracownia", "topic": "n64/c4/in2",
        "value_key": "val", "payload_on": "1", "payload_off": "0", "device_class": "motion",
    }
    assert found[-1] == {
        "kind": "switch", "input_id": "out1", "name": "Syrena Ogród", "topic": "n64/c4/out1",
        "command_topic": "n64/c4/cmd/out/1", "payload_on": "1", "payload_off": "0", "availability_topic": "n64/c4/stat",
    }


def _switch(**fields) -> dict:
    lines = "".join(f"      {key}: {value}\n" for key, value in {
        "name": "Syrena", "state_topic": "n64/c4/out1", "payload_on": '"1"', "payload_off": '"0"', **fields}.items())
    (one,) = parse(f"mqtt:\n  switch:\n    -\n{lines}")[1]
    return one


@pytest.mark.parametrize("fields", [
    {},
    {"command_topic": "n64/d5/cmd/out/1"},
    {"command_topic": "n64/c4/cmd/part/1"},
    {"command_topic": "boneio/blk123456/cmd/output/siren/set"},
    {"command_topic": "n64/c4/cmd/out/1/#"},
    {"command_topic": "n64/c4/cmd/out/1", "state_on": '"on"'},
])
def test_an_output_without_a_command_topic_of_this_panel_is_its_state_only(fields):
    one = _switch(**fields)
    assert "command_topic" not in one and one["topic"] == "n64/c4/out1"


@pytest.mark.parametrize("available", [
    "{topic: n64/d5/stat}", "{topic: 5}", "[n64/c4/stat]", "{topic: n64/c4/stat, payload_available: up}"])
def test_an_availability_that_cannot_be_used_is_left_out(available):
    one = _switch(command_topic="n64/c4/cmd/out/1", availability=available)
    assert one["command_topic"] == "n64/c4/cmd/out/1" and "availability_topic" not in one


def test_the_class_is_guessed_from_the_start_of_a_word_in_the_name():
    classes = {f["input_id"]: f.get("device_class") for f in parse(FILE)[1]}
    assert classes == {
        "in2": "motion", "in3": "window", "in4": "door", "in5": "garage_door", "in6": "smoke",
        "in7": "moisture", "in8": None, "in9": None, "out1": None,
    }


def test_a_template_without_json_gives_no_value_key_and_a_bare_mqtt_section_is_read():
    text = 'mqtt:\n  binary_sensor:\n    - name: Ruch\n      state_topic: n64/x1/in1\n      value_template: "{{ value }}"\n'
    panel, (line,), skipped = parse(text)
    assert (panel, skipped) == ("x1", {})
    assert "value_key" not in line and line["device_class"] == "motion"


def test_a_zone_is_on_whenever_it_is_not_disarmed():
    text = 'mqtt:\n  alarm_control_panel:\n    - name: Dom\n      state_topic: n64/c4/part1\n      command_topic: "n64/c4/cmd/part/1"\n'
    _, (zone,), _ = parse(text)
    assert zone == {"kind": "alarm_control_panel", "input_id": "part1", "name": "Dom (part1)",
                    "topic": "n64/c4/part1", "payload_off": "disarmed"}


def test_a_line_without_a_name_is_named_after_its_topic():
    _, (line,), _ = parse("mqtt:\n  binary_sensor:\n    - state_topic: n64/c4/in12\n")
    assert line["name"] == "in12"


@pytest.mark.parametrize(
    ("text", "says"),
    [
        ("binary_sensor: [", "not YAML"),
        ("mqtt: !include ropam.yaml\n", "not YAML"),
        ("[" * 100_000, "not YAML"),
        ("", "no mqtt"),
        ("- a\n- b\n", "no mqtt"),
        ("pakiet:\n  homeassistant: {}\n", "no mqtt"),
        ("mqtt: [1, 2]\n", "no mqtt"),
        ("mqtt:\n  binary_sensor: {name: x}\n", "binary_sensor is not a list"),
        ("mqtt:\n  binary_sensor:\n    - just a string\n", "binary_sensor 1"),
        ("mqtt:\n  binary_sensor:\n    - name: X\n", "state_topic"),
        ("mqtt:\n  switch:\n    - name: X\n      state_topic: [n64/c4/out1]\n", "state_topic"),
        ("mqtt:\n  binary_sensor:\n    - name: [X]\n      state_topic: n64/c4/in1\n", "name"),
        ("mqtt:\n  binary_sensor:\n    - name: 12\n      state_topic: n64/c4/in1\n", "name is not text"),
        ("mqtt:\n  binary_sensor:\n    - name: X\n      state_topic: home/kitchen/door\n", "not a Ropam topic"),
        ("mqtt:\n  binary_sensor:\n    - name: X\n      state_topic: 'n64/c4/#'\n", "not a Ropam topic"),
        ("mqtt:\n  binary_sensor:\n    - name: X\n      state_topic: n64/c4/in1\n"
         "    - name: Y\n      state_topic: n64/d5/in2\n", "more than one panel"),
        ("mqtt:\n  binary_sensor:\n    - name: X\n      state_topic: n64/c4/in1\n      payload_on: {a: 1}\n",
         "payload_on"),
        ("mqtt:\n  sensor:\n    - state_topic: n64/c4/ai1\n", "nothing to import"),
    ],
)
def test_a_file_that_is_not_a_ropam_package_says_why(text, says):
    with pytest.raises(RopamFileError, match=says):
        parse(text)


def test_a_file_too_large_is_refused_before_it_is_read():
    with pytest.raises(RopamFileError, match="larger than"):
        parse("#" * (MAX_SIZE + 1))


def test_more_lines_than_a_panel_has_are_refused():
    entries = "".join(f"    - state_topic: n64/c4/in{n}\n" for n in range(300))
    with pytest.raises(RopamFileError, match="more"):
        parse("mqtt:\n  binary_sensor:\n" + entries)
