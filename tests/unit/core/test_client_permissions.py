"""Client permissions: a key's own, the CAN table, and what a save of a section changes."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from boneio.core.auth import client_permissions as cp
from boneio.core.auth.api_keys import ApiKey, KeyScope
from boneio.core.config import models


def _helper(section=None):
    return SimpleNamespace(cached_section=lambda name: section if name == cp.SECTION else None)


def _key(scope: KeyScope, **permissions) -> ApiKey:
    # No permissions given: a key that predates them, as an old key file holds it.
    return ApiKey("id", "key", "pawel", scope, "", "", "", permissions=permissions or None)


def test_the_defaults_here_are_the_models():
    assert models.load("client_permissions", {}) == cp.DEFAULTS


def test_a_key_that_predates_permissions_has_what_earlier_keys_had():
    assert _key(KeyScope.INTEGRATION).effective_permissions() == {
        "control": True, "alarm": True, "system": True, "areas": True, "area_names": True, "names": False}
    assert _key(KeyScope.WRITE).effective_permissions() == {
        "control": True, "config": True, "areas": True, "names": True}
    assert _key(KeyScope.READ).effective_permissions() == {}
    assert _key(KeyScope.PROPOSE).effective_permissions() == {}


def test_a_field_with_no_stored_value_is_off_so_a_later_permission_is_never_granted_silently():
    key = _key(KeyScope.WRITE, names=True, control="yes", areas=1, unknown=True)
    assert key.effective_permissions() == {"control": False, "config": False, "areas": False, "names": True}
    key.permissions = "garbage"
    assert not any(key.effective_permissions().values())


def test_two_keys_of_one_scope_are_judged_apart():
    narrow, wide = _key(KeyScope.WRITE, **{**{"control": True, "config": True, "areas": True, "names": True}, "names": False}), _key(KeyScope.WRITE)
    assert cp.missing(narrow, {"config", "names"}) == "names"
    assert cp.missing(wide, {"config", "names"}) is None


def test_missing_names_the_first_that_is_off_and_an_action_without_a_field_is_off():
    key = _key(KeyScope.WRITE, **{**{"control": True, "config": True, "areas": True, "names": True}, "names": False, "areas": False})
    assert cp.missing(key, {"config", "names", "areas"}) == "areas"
    assert cp.missing(key, {"config"}) is None
    assert cp.missing(_key(KeyScope.WRITE), {"system"}) == "system"
    assert cp.missing(_key(KeyScope.READ), {"config"}) == "config"


def test_the_refusal_names_the_key_and_where_to_change_it():
    text = cp.refusal_text(_key(KeyScope.WRITE), "names")
    assert "'names'" in text and "'key'" in text and "Settings > Access > API keys > Permissions" in text


def test_without_the_section_the_can_defaults_apply():
    assert cp.allowed(_helper(), "boneio_black", "control")
    assert not cp.allowed(_helper(), "boneio_black", "areas")


def test_a_can_field_left_out_keeps_its_default_and_one_given_wins():
    helper = _helper({"boneio_black": {"names": True, "control": False}})
    assert cp.allowed(helper, "boneio_black", "names")
    assert not cp.allowed(helper, "boneio_black", "control")
    assert not cp.allowed(helper, "boneio_black", "areas")


def test_a_column_that_is_gone_or_an_action_without_a_field_is_refused():
    assert not cp.allowed(_helper(), "mcp", "names")
    assert not cp.allowed(_helper(), "boneio_black", "config")


def test_a_configuration_that_cannot_be_read_gives_the_defaults():
    def broken(name):
        raise ValueError("no file")

    assert cp.allowed(SimpleNamespace(cached_section=broken), "boneio_black", "control")


def test_the_helper_gives_the_section_without_loading_the_file():
    from boneio.core.config.config_helper import ConfigHelper

    helper = ConfigHelper(name="black", serial_override="blk0001")
    assert helper.cached_section(cp.SECTION) is None
    assert cp.allowed(helper, "boneio_black", "control")
    helper._config_cache = {cp.SECTION: {"boneio_black": {"control": False}}}
    assert helper.cached_section(cp.SECTION) == {"boneio_black": {"control": False}}
    assert not cp.allowed(helper, "boneio_black", "control")


@pytest.mark.parametrize(("platform", "action"), [
    ("update", "system"), ("button", "system"), ("switch", "control"), ("alarm_control_panel", "alarm"),
    ("number", "control"), ("cover", "control"),
])
def test_an_alarm_panel_is_alarm_an_update_and_a_button_system_the_rest_control(platform, action):
    assert cp.command_action(platform) == action


OUT = {"id": "out1", "name": "Lamp", "area": "salon", "pin": 0}


@pytest.mark.parametrize(("section", "old", "new", "expected"), [
    # A name changed.
    ("output", [OUT], [{**OUT, "name": "Lampa"}], {"names"}),
    # An area changed, set, or cleared.
    ("output", [OUT], [{**OUT, "area": "kuchnia"}], {"areas"}),
    ("output", [OUT], [{**OUT, "area": None}], {"areas"}),
    ("output", [{"id": "o", "name": "x"}], [{"id": "o", "name": "x", "area": "salon"}], {"areas"}),
    # Both in one entry.
    ("output", [OUT], [{**OUT, "name": "Lampa", "area": "kuchnia"}], {"names", "areas"}),
    # Another field only: configuration, nothing more.
    ("output", [OUT], [{**OUT, "pin": 5}], set()),
    ("output", [OUT], [dict(OUT)], set()),
    # An empty area is none.
    ("output", [{"id": "o", "name": "x"}], [{"id": "o", "name": "x", "area": ""}], set()),
    # An entry added, with or without a name or area, is configuration only; so is one removed.
    ("output", [OUT], [OUT, {"id": "o2", "name": "New", "area": "salon"}], set()),
    ("output", [OUT], [OUT, {"id": "o2"}], set()),
    ("output", [OUT, {"id": "o2", "name": "Two"}], [OUT], set()),
    # Removing one and adding another in one save may be a rename: all of it.
    ("output", [OUT], [{"id": "other", "name": "Lamp", "area": "salon"}], {"names", "areas"}),
    ("output", [OUT, {"id": "o2", "name": "Two"}], [OUT, {"id": "o3", "name": "Three"}], {"names", "areas"}),
    # An id changed is a removal and an addition.
    ("cover", [{"id": "c1", "name": "Blind"}], [{"id": "c2", "name": "Blind"}], {"names", "areas"}),
    # Order does not matter where entries have ids.
    ("output", [OUT, {"id": "o2", "name": "Two"}], [{"id": "o2", "name": "Two"}, OUT], set()),
    # The areas section is areas, whatever changed in it.
    ("areas", [{"id": "salon", "name": "Salon"}], [{"id": "salon", "name": "Salon 2"}], {"areas"}),
    ("areas", [{"id": "salon", "name": "Salon"}], [], {"areas"}),
    ("areas", [{"id": "salon", "name": "Salon"}], [{"id": "salon", "name": "Salon"}], set()),
    # A section without a rule of its own pairs by id ...
    ("virtual_energy_sensor", [{"id": "v", "name": "A"}], [{"id": "v", "name": "B"}], {"names"}),
    ("remote_outputs", [{"id": "r", "name": "A"}], [{"id": "r2", "name": "A"}], {"names", "areas"}),
    # ... and entries without one by position.
    ("remote_inputs", [{"name": "A"}, {"name": "B"}], [{"name": "A"}, {"name": "C"}], {"names"}),
    ("remote_inputs", [{"name": "A", "x": 1}], [{"name": "A", "x": 2}], set()),
    ("remote_inputs", [{"name": "A"}], [{"name": "A"}, {"name": "B"}], set()),
    ("remote_inputs", [{"name": "A"}, {"name": "B"}], [{"name": "A"}], set()),
    ("remote_inputs", [{"name": "A", "area": "x"}], [{"name": "A", "area": "y"}], {"areas"}),
    # An output without an id is paired by the id its name gives it: a new name is a new id.
    ("output", [{"name": "Salon Lamp"}], [{"name": "Salon Lamp", "pin": 1}], set()),
    ("output", [{"name": "Salon Lamp"}], [{"name": "Other"}], {"names", "areas"}),
    # An input by its pin when it has no id; a dictionary section is one entry.
    ("event", [{"pin": "P8_7", "area": "a"}], [{"pin": "P8_7", "area": "b"}], {"areas"}),
    ("location", {"name": "x"}, {"name": "y"}, {"names"}),
    # A section that was not there.
    ("output", None, [OUT], set()),
    ("output", [OUT], None, set()),
])
def test_what_a_save_changes(section, old, new, expected):
    assert cp.changed_actions(section, old, new) == expected


def test_every_save_needs_config_besides():
    assert cp.write_requirements("output", [OUT], [{**OUT, "name": "x"}]) == {"config", "names"}
    assert cp.write_requirements("output", [OUT], [dict(OUT)]) == {"config"}


def _held(section, in_memory=True):
    """A helper whose cache can be emptied, as a failed reload does."""
    helper = SimpleNamespace(config_in_memory=in_memory, section=section)
    helper.cached_section = lambda name: helper.section if helper.config_in_memory and name == cp.SECTION else None
    return helper


def test_a_failed_reload_keeps_the_last_table_instead_of_the_defaults():
    helper = _held({"boneio_black": {"control": False}})
    assert not cp.allowed(helper, "boneio_black", "control")
    helper.config_in_memory = False  # what a failed reload leaves
    assert not cp.allowed(helper, "boneio_black", "control")
    helper.config_in_memory = True
    helper.section = None  # populated again, section gone: the defaults really apply
    assert cp.allowed(helper, "boneio_black", "control")


def test_without_a_table_ever_read_the_defaults_apply_while_the_cache_is_empty():
    assert cp.allowed(_held(None, in_memory=False), "boneio_black", "control")


def test_a_can_field_that_is_no_boolean_is_off():
    helper = _held({"boneio_black": {"names": "no", "control": 1, "areas": None}})
    assert not cp.allowed(helper, "boneio_black", "names")
    assert not cp.allowed(helper, "boneio_black", "control")
    assert not cp.allowed(helper, "boneio_black", "areas")


def test_a_nested_name_or_area_in_a_paired_entry_is_a_rename():
    old = [{"id": "irr", "zones": [{"name": "Lawn", "area": "garden"}]}]
    assert cp.changed_actions("irrigation", old, [{"id": "irr", "zones": [{"name": "Grass", "area": "garden"}]}]) == {"names"}
    assert cp.changed_actions("irrigation", old, [{"id": "irr", "zones": [{"name": "Lawn", "area": "yard"}]}]) == {"areas"}
    assert cp.changed_actions("irrigation", old, [{"id": "irr", "zones": [{"name": "Lawn", "area": "garden"}]}]) == set()
