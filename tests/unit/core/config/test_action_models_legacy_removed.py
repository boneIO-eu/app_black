"""Remote outputs and covers are reached by output and cover actions only.

Migration v11 rewrites the action types that used to reach them; the models
no longer know those types, and an output action keeps every light field a
remote light takes.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from boneio.core.config import models

LEGACY = ("remote_output", "remote_cover", "output_over_mqtt", "cover_over_mqtt")
SCHEMA = Path(__file__).parents[4] / "boneio" / "webui" / "schema" / "event.schema.json"


def _event(action: dict) -> list[dict]:
    return [{"id": "e", "pin": "P8_30", "actions": {"single": [action]}}]


#: Each legacy type as it was written when the models still took it.
LEGACY_ACTIONS = {
    "remote_output": {"remote_device": "esp", "output_id": "lamp"},
    "remote_cover": {"remote_device": "esp", "cover_id": "blind"},
    "output_over_mqtt": {"boneio_id": "other", "boneio_output": "lamp", "action_mqtt_msg": "ON"},
    "cover_over_mqtt": {"boneio_id": "other", "boneio_cover": "blind", "action_mqtt_msg": "OPEN"},
}


@pytest.mark.parametrize("kind", LEGACY)
def test_legacy_action_types_rejected(kind):
    errors = models.validate("event", _event({"action": kind, **LEGACY_ACTIONS[kind]}))
    assert errors, kind


def test_schema_has_no_legacy_action_types():
    schema = json.loads(SCHEMA.read_text())
    defs = schema.get("$defs", {})
    assert not {"OutputOverMqttAction", "CoverOverMqttAction", "RemoteOutputAction",
                "RemoteCoverAction"} & defs.keys()
    tags = set()
    for definition in defs.values():
        action = definition.get("properties", {}).get("action", {})
        tags.update(action.get("enum", []))
        if "const" in action:
            tags.add(action["const"])
    assert tags and not tags & set(LEGACY)
    for definition in defs.values():
        refused = definition.get("propertyNames", {}).get("not", {}).get("enum", [])
        assert not {"boneio_id", "remote_device", "output_id", "cover_id"} & set(refused)


def test_output_action_keeps_the_light_fields_through_loading():
    light = {"brightness": 120, "brightness_step": 10, "color_temp": 300, "rgb": [1, 2, 3],
             "transition": "1s", "effect": 7, "palette": 3, "effect_speed": 100,
             "effect_intensity": 50, "colors": [[255, 0, 0]], "presets": ["Rainbow"]}
    loaded = models.load("event", _event({"action": "output", "boneio_output": "lamp",
                                          "action_output": "ON", **light}))
    action = loaded[0]["actions"]["single"][0]
    assert {k: action.get(k) for k in light if k != "transition"} == {
        k: v for k, v in light.items() if k != "transition"
    }
    assert action.get("transition") is not None


def test_an_esphome_effect_name_is_kept():
    loaded = models.load("event", _event({"action": "output", "boneio_output": "lamp",
                                          "action_output": "ON", "effect": "Rainbow"}))
    assert loaded[0]["actions"]["single"][0]["effect"] == "Rainbow"
