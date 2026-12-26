"""Config checks leave a malformed entry for the schema to report, instead of raising."""

from __future__ import annotations

import pytest

from boneio.core.config.yaml_util import merge_board_config, validate_section

BONEIO = {"config_version": 7, "name": "t", "version": 1.1, "device_type": "24x16A"}


@pytest.mark.parametrize("value", [None, 7, ["OUT_01"]])
def test_an_output_named_by_a_non_string_is_left_alone(value):
    # .lower() on it raised AttributeError, at start-up as much as on a save.
    config = merge_board_config({"boneio": dict(BONEIO), "output": [{"boneio_output": value}]})
    assert config["output"] == [{"boneio_output": value}]


def test_an_output_named_by_a_string_is_still_mapped():
    config = merge_board_config({"boneio": dict(BONEIO), "output": [{"boneio_output": "OUT_01"}]})
    assert "kind" in config["output"][0]


@pytest.mark.parametrize("actions", [None, [], "x", 7, {"on_turn_on": True}, {"on_turn_off": "x"}])
def test_a_virtual_switch_whose_actions_are_not_a_dict_is_reported_not_a_crash(actions):
    errors = validate_section("virtual_switch", [{"name": "Night", "actions": actions}], None)
    assert errors and all("actions" in e for e in errors)


@pytest.mark.parametrize("trigger", ["x", 7, ["sunset"], {"event": "sunset", "earliest": 7, "latest": "21:00"}])
def test_a_schedule_with_a_malformed_trigger_is_reported_not_a_crash(trigger):
    entry = {"name": "Dusk", "trigger": trigger, "actions": [{"action": "mqtt", "topic": "t", "action_mqtt_msg": "m"}]}
    assert validate_section("schedule", [entry], None)


class TestIdUniqueness:
    """Each list's ids are checked within that list."""

    @staticmethod
    def _errors(doc):
        return {s: e for s, data in doc.items() if (e := validate_section(s, data, None))}

    def test_output_groups_alone_do_not_raise(self):
        assert self._errors({"output_group": [{"id": "all", "outputs": ["OUT_01"]}]}) == {}

    def test_duplicate_group_ids_are_refused(self):
        groups = [{"id": "all", "outputs": ["OUT_01"]}, {"id": "all", "outputs": ["OUT_02"]}]
        assert self._errors({"output_group": groups}) == {"output_group": ["output_group: Output IDs are not unique: all."]}

    def test_a_duplicate_output_is_reported_on_the_outputs_only(self):
        outputs = [{"id": "a", "kind": "gpio", "pin": 1, "output_type": "switch"},
                   {"id": "a", "kind": "gpio", "pin": 2, "output_type": "switch"}]
        groups = [{"id": "all", "outputs": ["a"]}]
        assert self._errors({"output": outputs, "output_group": groups}) == {
            "output": ["output: Output IDs are not unique: a."]
        }


def test_a_board_without_a_version_is_a_configuration_error_not_a_crash():
    from boneio.exceptions import ConfigurationException

    with pytest.raises(ConfigurationException, match="boneio.version"):
        merge_board_config({"boneio": {"name": "t", "device_type": "24x16A"}})


class TestBoardExpanders:
    """The board's own MCP23017s stay, whatever the section adds."""

    @staticmethod
    def _mcps(section):
        config = {"boneio": dict(BONEIO)}
        if section is not None:
            config["mcp23017"] = section
        return {e["id"]: e["address"] for e in merge_board_config(config)["mcp23017"]}

    def test_no_section_gives_the_board_pair(self):
        assert self._mcps(None) == {"mcp_left": 35, "mcp_right": 36}

    def test_an_added_expander_keeps_the_board_pair(self):
        # Writing one external expander used to drop both, and every OUT_xx with them.
        assert self._mcps([{"id": "mcp_ext_1", "address": 32}]) == {
            "mcp_left": 35, "mcp_right": 36, "mcp_ext_1": 32,
        }

    def test_an_entry_with_a_board_id_replaces_it(self):
        assert self._mcps([{"id": "mcp_left", "address": 39}]) == {"mcp_left": 39, "mcp_right": 36}

    @pytest.mark.parametrize("address", [35, "0x23"])
    def test_an_entry_at_a_board_address_replaces_it(self, address):
        # An older file may name the board's expander its own way.
        assert self._mcps([{"id": "mcp1", "address": address}]) == {"mcp_right": 36, "mcp1": address}
