import json
from pathlib import Path

import pytest

from boneio.core.remote.z2m_exposes import parse_bridge_devices

FIXTURE = Path(__file__).parent / "fixtures" / "z2m_bridge_devices.json"


@pytest.fixture(scope="module")
def devices():
    return {d.friendly_name: d for d in parse_bridge_devices(json.loads(FIXTURE.read_text()))}


def ent(devices, device, prop):
    return next(e for e in devices[device].entities if e.property == prop)


def test_coordinator_skipped(devices):
    assert "Coordinator" not in devices


def test_device_without_definition_skipped(devices):
    assert "unsupported" not in devices
    assert len(devices) == 10


def test_device_metadata(devices):
    d = devices["plug"]
    assert (d.ieee, d.model, d.vendor, d.description) == (
        "0x00158d0001a2b3c4", "TS011F", "Tuya", "Smart plug")


def test_plug_switch_and_numerics(devices):
    sw = ent(devices, "plug", "state")
    assert sw.kind == "switch" and sw.controllable
    assert sw.key == "0x00158d0001a2b3c4/state"
    assert (sw.value_on, sw.value_off) == ("ON", "OFF")
    power = ent(devices, "plug", "power")
    assert power.kind == "numeric" and power.unit == "W" and not power.controllable
    assert not power.diagnostic
    assert ent(devices, "plug", "linkquality").diagnostic


def test_child_lock_writable_binary_is_other(devices):
    cl = ent(devices, "plug", "child_lock")
    assert cl.kind == "other" and cl.label == "Child lock"
    assert not cl.controllable


def test_two_gang_endpoints(devices):
    e = ent(devices, "double_switch", "state_l2")
    assert e.kind == "switch" and e.endpoint == "l2" and e.controllable
    assert ent(devices, "double_switch", "state_l1").endpoint == "l1"


def test_light_features(devices):
    e = ent(devices, "bulb", "state")
    assert e.kind == "light" and e.controllable
    assert e.features == ("brightness", "color_temp", "color")
    assert e.value_on == "ON"


def test_readonly_binary(devices):
    c = ent(devices, "door", "contact")
    assert c.kind == "binary" and not c.controllable
    assert (c.value_on, c.value_off) == (False, True)
    assert ent(devices, "door", "battery").diagnostic
    assert ent(devices, "door", "voltage").diagnostic
    assert ent(devices, "motion", "occupancy").kind == "binary"


def test_action_enum(devices):
    a = ent(devices, "remote", "action")
    assert a.kind == "action"
    assert a.values[:2] == ("on", "off") and "brightness_stop" in a.values


def test_numeric_range_and_unit(devices):
    t = ent(devices, "climate_sensor", "temperature")
    assert t.kind == "numeric" and t.unit == "°C"
    b = ent(devices, "door", "battery")
    assert (b.value_min, b.value_max) == (0, 100)


def test_cover(devices):
    e = ent(devices, "blind", "state")
    assert e.kind == "cover" and e.controllable
    assert e.features == ("position",)


def test_climate(devices):
    c = ent(devices, "trv", "system_mode")
    assert c.kind == "climate" and c.controllable
    assert c.values == ("off", "heat", "auto")
    assert c.features == ("local_temperature", "current_heating_setpoint", "system_mode")
    lt = ent(devices, "trv", "local_temperature")
    assert lt.kind == "numeric" and not lt.controllable and not (lt.access & 2)
    sp = ent(devices, "trv", "current_heating_setpoint")
    assert sp.kind == "numeric" and sp.access & 2
    assert (sp.value_min, sp.value_max, sp.value_step) == (5, 30, 0.5)
    assert ent(devices, "trv", "child_lock").kind == "lock"  # e.child_lock() is a Lock expose


def test_lock(devices):
    e = ent(devices, "lock", "state")
    assert e.kind == "lock" and not e.controllable
    assert (e.value_on, e.value_off) == ("LOCK", "UNLOCK")


def test_unknown_expose_type_is_other():
    out = parse_bridge_devices([_dev([{"type": "weird", "name": "x", "property": "x", "access": 1}])])
    assert out[0].entities[0].kind == "other"


def test_malformed_entry_skipped_not_raised():
    good = {"type": "numeric", "name": "t", "property": "t", "access": 1}
    payload = [
        None, "x", 5, {}, {"ieee_address": "0x1"},
        {"ieee_address": "0x2", "friendly_name": "a", "type": "Router", "definition": "bad"},
        {"ieee_address": "0x3", "friendly_name": "a", "type": "Router", "definition": {"exposes": 7}},
        _dev([None, {}, {"type": "numeric"}, {"type": "light", "features": "x"},
              {"type": "light", "features": [{"type": "numeric", "property": "brightness"}]},
              {"type": "enum", "name": "a", "property": "a", "access": "x", "values": 3},
              {"type": "numeric", "name": "n", "property": "n", "access": 1, "value_min": "abc"},
              good]),
    ]
    out = parse_bridge_devices(payload)
    assert parse_bridge_devices(None) == []
    names = [e.property for d in out for e in d.entities]
    assert "t" in names and "n" in names


def _dev(exposes):
    return {"ieee_address": "0x9", "friendly_name": "d", "type": "Router",
            "definition": {"model": "m", "vendor": "v", "description": "d", "exposes": exposes}}
