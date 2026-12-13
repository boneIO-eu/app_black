"""An entry's ``area`` must name an area of the ``areas`` section; a file that breaks this still loads."""

from __future__ import annotations

import logging

from boneio.core.config.area_references import AREA_SECTIONS, dangling_area_errors, warn_dangling_areas
from boneio.core.config.yaml_util import load_config_from_string

AREAS = [{"id": "kitchen", "name": "Kitchen"}, {"id": 2, "name": "Two"}]


def test_every_reference_that_holds_is_clean():
    config = {
        "areas": AREAS,
        "output": [{"id": "lamp", "area": "kitchen"}, {"id": "bare"}, {"id": "empty", "area": ""}],
        "cover": [{"id": "blind", "area": 2}],
    }
    assert dangling_area_errors(config) == []


def test_the_area_and_the_device_are_named():
    config = {"areas": AREAS, "output": [{"id": "lamp", "area": "attic"}], "cover": [{"area": "kitchen"}]}
    assert dangling_area_errors(config) == [
        "output[0].area: there is no area 'attic' (output 'lamp' is in it); add it to areas or clear the field."
    ]


def test_with_no_areas_section_every_reference_dangles():
    errors = dangling_area_errors({"event": [{"name": "Door", "area": "hall"}]})
    assert len(errors) == 1 and "event[0].area" in errors[0] and "Door" in errors[0]


def test_only_the_sections_asked_for_are_checked():
    config = {"areas": [], "output": [{"id": "a", "area": "x"}], "cover": [{"id": "b", "area": "x"}]}
    assert len(dangling_area_errors(config, ("cover",))) == 1


def test_malformed_entries_do_not_crash():
    config = {"areas": ["junk", {"name": "no id"}, None], "output": [None, "x", {"area": "q"}], "cover": "not a list"}
    assert len(dangling_area_errors(config)) == 1


def test_every_section_with_an_area_field_is_covered():
    import json

    from boneio.core.config import models
    from boneio.core.config.json_schema import section_schema

    holders = set()
    for name in models.SECTIONS - {"areas"}:
        schema, defs = section_schema(name)
        if '"area"' in json.dumps([schema, defs]):
            holders.add(name)
    assert holders <= set(AREA_SECTIONS), holders - set(AREA_SECTIONS)


def test_a_file_with_a_dangling_area_still_loads_and_the_log_says_which(caplog):
    text = (
        "boneio:\n  name: t\n  version: 1.1\n  device_type: 24x16A\n"
        "areas:\n  - id: hall\n    name: Hall\n"
        "output:\n  - name: OUT 01\n    boneio_output: OUT_01\n    output_type: switch\n    area: attic\n"
    )
    with caplog.at_level(logging.WARNING, logger="boneio.core.config.area_references"):
        config = load_config_from_string(text)
        warn_dangling_areas(config)
    assert config["output"][0]["area"] == "attic"
    assert "'attic'" in caplog.text and "OUT 01" in caplog.text and "without an area" in caplog.text
