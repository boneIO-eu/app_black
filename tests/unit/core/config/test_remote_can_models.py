"""remote_devices / remote_inputs entries for an Edge Input 4 on CAN."""

from __future__ import annotations

from boneio.core.config.yaml_util import validate_section

BONEIO = {"config_version": 8, "name": "t", "version": 1.1, "device_type": "24x16A"}


def device(**over):
    entry = {"id": "ein4_hall", "name": "Hall", "protocol": "can", "device_type": "edge_input4",
             "can": {"serial": "A83C6B64"}}
    entry.update(over)
    return entry


def can_input(**over):
    entry = {"id": "hall_1", "remote_source": "can", "device_id": "ein4_hall", "input_id": "1", "mode": "event"}
    entry.update(over)
    return entry


def test_valid_can_device():
    assert validate_section("remote_devices", [device()], BONEIO) == []


def test_serial_must_be_eight_hex_digits():
    for bad in ("a83c6b6", "a83c6b6g", "0xa83c6b6"):
        assert validate_section("remote_devices", [device(can={"serial": bad})], BONEIO), bad


def test_can_block_only_with_protocol_can():
    assert validate_section("remote_devices", [device(protocol="mqtt", device_type="boneio_black")], BONEIO)


def test_protocol_can_needs_block_and_type():
    no_block = device()
    del no_block["can"]
    assert validate_section("remote_devices", [no_block], BONEIO)
    assert validate_section("remote_devices", [device(device_type="generic")], BONEIO)


def test_can_input_id_is_an_input_number():
    # 1-4 on an Edge Input 4, the IN number on a Black: the device decides at registration.
    assert validate_section("remote_inputs", [can_input(input_id="4")], BONEIO) == []
    assert validate_section("remote_inputs", [can_input(input_id="49")], BONEIO) == []
    for wrong in ("0", "65", "IN_05", ""):
        assert validate_section("remote_inputs", [can_input(input_id=wrong)], BONEIO), wrong


def test_a_black_on_can():
    assert validate_section("remote_devices", [device(device_type="boneio_black")], BONEIO) == []


def test_other_sources_keep_free_input_ids():
    entry = can_input(remote_source="mqtt", input_id="5")
    assert validate_section("remote_inputs", [entry], BONEIO) == []
