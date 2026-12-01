"""Device definitions must build every entity they declare.

The coordinator skips a register or an additional entity it cannot build and only
logs a warning, so a typo in a definition ships as a missing Home Assistant entity.
"""

import json
from pathlib import Path

import pytest

DEVICES = Path(__file__).parents[3] / "boneio" / "modbus" / "devices"
FILES = sorted(DEVICES.glob("*/*.json"))

# Entity types the coordinator builds (__init_modbus_entities__, __init_derived_sensors__).
REGISTER_TYPES = {
    "sensor",
    "text_sensor",
    "binary_sensor",
    "writeable_sensor",
    "writeable_sensor_discrete",
    "writeable_binary_sensor_discrete",
}
ADDITIONAL_TYPES = {"sensor", "text_sensor", "select", "switch"}


def _key(name: str) -> str:
    return name.replace(" ", "").replace("_", "").lower()


# sdm630: two duplicated register names; socomec_e23: Active_Power_Phase2 lies past
# its block; wanas415: an additional entity reuses a register name ("Dzień tygodnia").
_KNOWN_BAD = {"sdm630", "socomec_e23", "wanas415"}


@pytest.mark.parametrize(
    "path",
    [
        pytest.param(p, marks=pytest.mark.xfail(strict=True, reason="known data gaps"))
        if p.stem in _KNOWN_BAD
        else p
        for p in FILES
    ],
    ids=lambda p: p.stem,
)
def test_names_sources_and_types_are_consistent(path):
    d = json.loads(path.read_text(encoding="utf-8"))
    registers = [(b, r) for b in d["registers_base"] for r in b["registers"]]
    names = [_key(r["name"]) for _, r in registers]
    # One decoded name per device: it is the HA unique_id and the MQTT payload key.
    assert len(names) == len(set(names))
    for b, r in registers:
        assert b["base"] <= r["address"] < b["base"] + b["length"], r["name"]
        assert r.get("entity_type", "sensor") in REGISTER_TYPES, r["name"]
    for a in d.get("additional_entities", []):
        assert a.get("entity_type", "sensor") in ADDITIONAL_TYPES, a["name"]
        assert _key(a["name"]) not in names, a["name"]
        sources = a["source"] if isinstance(a["source"], list) else [a["source"]]
        for src in sources:
            assert _key(src) in names, (a["name"], src)
