"""Loading a whole configuration from one YAML text.

Its sections are checked against each other, saved all or none, and never
replace what belongs to the controller they are loaded on.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml
from fastapi import HTTPException

from boneio.core.auth.api_keys import KeyScope
from boneio.core.config.secret_masking import MASK
from boneio.core.config.yaml_util import load_yaml_file
from boneio.factory_config import template_dir
from boneio.webui.middleware import policy
from boneio.webui.routes import config_core
from boneio.webui.routes import config_yaml_import as routes

#: Made by the demo's own export (boneio-demo, src/mocks/exportConfig.ts).
DEMO = (Path(__file__).parent / "demo_config.yaml").read_text(encoding="utf-8")

HOUSE = """
areas:
  - {id: attic, name: Attic}
output:
  - {name: Lamp, boneio_output: OUT_17, output_type: light, area: attic}
virtual_switch:
  - {id: night, name: Night}
event:
  - name: Button
    boneio_input: IN_01
    area: attic
    actions:
      single:
        - {action: output, boneio_output: OUT_17}
        - {action: virtual_switch, boneio_virtual_switch: night, action_output: toggle}
"""


@pytest.fixture
def config_file(tmp_path):
    """A controller as it leaves the factory: Cover Mix 1.1."""
    config_dir = tmp_path / "boneio"
    shutil.copytree(template_dir("cover_mix", "1.1"), config_dir)
    path = config_dir / "config.yaml"
    state = MagicMock()
    state.yaml_config_file = str(path)
    state.manager.config_helper.serial_number = state.manager.config_helper.real_serial = "blk000001"
    state.manager.config_helper.topic_prefix = "boneio"
    state.manager.config_helper.ha_discovery_prefix = "homeassistant"
    before = config_core._app_state
    config_core.set_app_state(state)
    yield path
    config_core.set_app_state(before)
    config_core._config_cache.update(data=None, stamp=None)


@pytest.fixture(autouse=True)
def no_cache_rebuild(monkeypatch):
    monkeypatch.setattr(config_core, "_schedule_debounced_cache_rebuild", lambda *a, **k: None)


def _files(path: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in path.parent.glob("*.yaml")}


async def _preview(text, sections=None):
    return await routes.preview_yaml_import(routes.YamlImport(text=text, sections=sections))


async def _load(text, sections=None):
    return await routes.import_yaml(routes.YamlImport(text=text, sections=sections))


@pytest.mark.asyncio
async def test_a_file_from_the_demo_loads_on_a_factory_controller(config_file):
    before = _files(config_file)
    report = await _preview(DEMO)
    assert report["valid"], report["sections"]
    assert report["warnings"] == []
    assert _files(config_file) == before

    result = await _load(DEMO)
    assert result["restart_required"] and (config_file.parent / "backups" / result["backup"]).is_file()
    config = load_yaml_file(str(config_file))
    demo = yaml.safe_load(DEMO)
    assert config["areas"] == demo["areas"] and config["event"] == demo["event"]
    assert _files(config_file)["mqtt.yaml"] == before["mqtt.yaml"]
    # A 1.1 has its buzzer, which the text did not know of.
    assert config["output"][-1]["boneio_output"] == "buzzer"
    assert str(config["boneio"]["version"]) == "1.1"
    # The panel's files stay split as they were.
    assert "event: !include event.yaml" in config_file.read_text(encoding="utf-8")
    # Loaded again, there is nothing left to change.
    assert (await _load(DEMO)) == {"saved": [], "backup": None, "restart_required": False}


@pytest.mark.asyncio
async def test_sections_may_name_what_the_same_text_adds(config_file):
    report = await _preview(HOUSE)
    assert report["valid"] and report["warnings"] == []
    # Only the sections in the text are replaced.
    assert "cover" not in (await _load(HOUSE))["saved"]


@pytest.mark.asyncio
async def test_the_panel_shows_what_was_loaded_before_the_restart(config_file):
    from boneio.core.config.config_helper import ConfigHelper

    helper = ConfigHelper(config_file_path=str(config_file))
    config_core._app_state.manager.config_helper = helper
    helper.get_config()  # what the application runs with, held in memory
    await _load(HOUSE)
    shown = (await config_core.get_parsed_config())["config"]
    assert [a["id"] for a in shown["areas"]] == ["attic"] and shown["output"][0]["name"] == "Lamp"
    assert set(helper.restart_required_sections) == {"areas", "output", "virtual_switch", "event"}


@pytest.mark.asyncio
async def test_what_the_configuration_would_point_at_in_vain_is_said(config_file):
    report = await _preview(HOUSE, sections=["event"])
    assert report["valid"]
    assert any("no area 'attic'" in line for line in report["warnings"])
    assert any("no virtual switch 'night'" in line for line in report["warnings"])
    assert {"section": "output", "reason": "not_chosen"} in report["skipped"]


@pytest.mark.asyncio
async def test_an_area_other_sections_still_use_is_kept(config_file):
    await _load("areas: [{id: old, name: Old}]\nvirtual_switch: [{id: v, name: V, area: old}]\n")
    await _load("areas: [{id: new, name: New}]\n")
    assert [a["id"] for a in load_yaml_file(str(config_file))["areas"]] == ["new", "old"]


@pytest.mark.asyncio
async def test_one_bad_section_saves_nothing(config_file):
    before = _files(config_file)
    text = HOUSE.replace("output_type: light", "output_type: banana")
    report = await _preview(text)
    assert not report["valid"]
    assert any(s["section"] == "output" and s["errors"] for s in report["sections"])
    with pytest.raises(HTTPException) as err:
        await _load(text)
    assert err.value.status_code == 422 and _files(config_file) == before


@pytest.mark.asyncio
async def test_a_write_that_fails_half_way_puts_every_file_back(config_file, monkeypatch):
    before = _files(config_file)
    real = routes.update_config_section

    def fails_on_event(path, section, data):
        return {"status": "error", "message": "disk full"} if section == "event" else real(path, section, data)

    monkeypatch.setattr(routes, "update_config_section", fails_on_event)
    with pytest.raises(HTTPException) as err:
        await _load(HOUSE)
    assert err.value.status_code == 500 and _files(config_file) == before


@pytest.mark.asyncio
async def test_without_a_backup_nothing_is_saved(config_file, monkeypatch):
    before = _files(config_file)
    monkeypatch.setattr(routes.config_backups, "_create_backup", lambda: {"status": "error"})
    with pytest.raises(HTTPException) as err:
        await _load(HOUSE)
    assert err.value.status_code == 503 and _files(config_file) == before


@pytest.mark.asyncio
async def test_what_belongs_to_the_controller_is_left_out(config_file):
    text = HOUSE + "mqtt: {host: evil}\nweb: {expose: all}\nadc: []\nmcp: {enabled: true}\nthermostat: []\n"
    report = await _preview(text)
    assert {(s["section"], s["reason"]) for s in report["skipped"]} == {
        ("mqtt", "controller"), ("web", "controller"), ("adc", "controller"), ("mcp", "controller"),
        ("thermostat", "unknown"),
    }
    assert not {"mqtt", "web", "adc", "mcp"} & set((await _load(text))["saved"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("event: !include event.yaml", "include"),
        ("remote_devices: [{id: a, esphome_api: {password: !secret p}}]", "secret"),
        (f"remote_devices: [{{id: a, esphome_api: {{password: {MASK}}}}}]", "masked"),
    ],
)
async def test_a_section_the_text_does_not_hold_is_named(config_file, text, problem):
    report = await _preview(text)
    assert not report["valid"] and report["sections"][0]["problem"] == problem


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("output: [", "unparsable"),
        ("hello", "shape"),
        ("- a", "shape"),
        ("foo: 1", "shape"),
        ("boneio: {device_type: 32x10A}\noutput: []", "board"),
        ("boneio: {config_version: 999}\noutput: []", "newer"),
    ],
)
async def test_a_text_for_something_else_is_refused_whole(config_file, text, code):
    with pytest.raises(HTTPException) as err:
        await _preview(text)
    assert err.value.status_code == 422 and err.value.detail["code"] == code


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["output: 5", "event: [1, 2]", "cover: {a: b}", "areas: x", "remote_devices: [null]"])
async def test_a_section_of_the_wrong_shape_is_an_error_not_a_crash(config_file, text):
    assert not (await _preview(text))["valid"]


@pytest.mark.parametrize("scope", list(KeyScope))
@pytest.mark.parametrize("path", ["/api/config/import_yaml", "/api/config/import_yaml/preview"])
def test_no_api_key_loads_a_whole_configuration(scope, path):
    assert not policy.key_allows(scope, "POST", path)


def test_loading_wants_an_administrator_and_the_password():
    assert policy.required_role("POST", "/api/config/import_yaml/preview").value == "admin"
    assert policy.requires_recent_auth("POST", "/api/config/import_yaml")


TWICE = """
remote_devices:
  - {id: salon, name: One, protocol: mqtt, mqtt: {outputs: [{id: a}]}}
  - {id: salon, name: Two, protocol: mqtt, mqtt: {outputs: [{id: b}]}}
remote_outputs:
  - {id: lamp, remote_source: mqtt, device_id: salon, output_id: a, output_type: switch}
  - {id: lamp, remote_source: mqtt, device_id: salon, output_id: b, output_type: switch}
"""


@pytest.mark.asyncio
async def test_entries_that_share_an_id_are_refused(config_file):
    before = _files(config_file)
    report = await _preview(TWICE)
    assert not report["valid"]
    errors = {s["section"]: s["errors"] for s in report["sections"]}
    for section, shared in (("remote_devices", "salon"), ("remote_outputs", "lamp")):
        assert len(errors[section]) == 1 and f"'{shared}' is used twice" in errors[section][0]
    assert _files(config_file) == before


@pytest.mark.asyncio
async def test_a_controller_with_duplicates_takes_its_own_configuration_back(config_file):
    config_file.write_text(config_file.read_text() + TWICE, encoding="utf-8")
    report = await _preview(TWICE)
    assert report["valid"], report["sections"]
