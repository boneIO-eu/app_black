"""The ``threshold`` section: a numeric sensor read as a binary one."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from boneio.core.config import models
from boneio.core.config.sections import secret_sections
from boneio.core.config.yaml_util import validate_section

BONEIO = {"config_version": 8, "name": "t", "version": 1.1, "device_type": "24x16A"}
SCHEMA = Path(models.__file__).parents[3] / "webui" / "schema" / "config.schema.json"


def entry(**over):
    data = {"id": "salon_za_cieplo", "sensor_id": "zigbee_0x00158d0004d5e6f7_temperature", "above": 25}
    data.update(over)
    return {k: v for k, v in data.items() if v is not None}


@pytest.mark.parametrize("bounds", [{"above": 25}, {"above": None, "below": 18}, {"above": 18, "below": 25}])
def test_above_below_or_a_band_is_accepted(bounds):
    assert validate_section("threshold", [entry(**bounds)], BONEIO) == []


def test_a_band_upside_down_is_refused():
    assert validate_section("threshold", [entry(above=25, below=18)], BONEIO)
    assert validate_section("threshold", [entry(above=25, below=25)], BONEIO)


def test_neither_bound_is_refused():
    assert validate_section("threshold", [entry(above=None)], BONEIO)


def test_a_negative_hysteresis_is_refused():
    assert validate_section("threshold", [entry(hysteresis=-0.5)], BONEIO)


def test_an_entry_reads_with_its_defaults_and_actions():
    action = {"action": "output", "boneio_output": "wentylator", "action_output": "ON"}
    (loaded,) = models.load("threshold", [entry(hysteresis=0.5, actions={"pressed": [action]})])
    assert loaded["hysteresis"] == 0.5
    assert loaded["show_in_ha"] is False
    assert loaded["actions"]["pressed"][0]["boneio_output"] == "wentylator"


def test_actions_are_checked_like_an_inputs():
    errors = validate_section("threshold", [entry(actions={"pressed": [{"action": "output"}]})], BONEIO)
    assert errors == ["threshold[0].actions.pressed[0].boneio_output: Field required"]


def test_threshold_is_in_the_schema_and_holds_no_secret():
    assert "threshold" in json.loads(SCHEMA.read_text())["properties"]
    assert "threshold" not in secret_sections()


def test_two_thresholds_with_one_id_are_refused():
    errors = validate_section("threshold", [entry(), entry(sensor_id="adc_tank")], BONEIO)
    assert errors and "both resolve to the identifier 'salon_za_cieplo'" in errors[0]
