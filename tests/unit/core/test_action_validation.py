"""Tests for action field validation in the WebUI config route.

Covers _validate_action_fields and _validate_section_actions to ensure
that hybrid action configs (e.g. output + topic) are rejected
before being written to disk.
"""

import pytest
from boneio.core.config import models
from boneio.webui.action_validation import (
    clean_action_fields as _clean_action_fields,
    hold_limit_errors,
    validate_action_fields as _validate_action_fields,
    validate_section_actions as _validate_section_actions,
)


# ---------------------------------------------------------------------------
# _validate_action_fields
# ---------------------------------------------------------------------------

class TestValidateActionFields:
    """Unit tests for _validate_action_fields."""

    # --- missing / unknown action type ---

    def test_missing_action_field_returns_error(self):
        assert _validate_action_fields({}) is not None

    def test_unknown_action_type_returns_error(self):
        err = _validate_action_fields({"action": "teleport"})
        assert err is not None
        assert "teleport" in err

    # --- output ---

    def test_valid_output_action(self):
        assert _validate_action_fields({
            "action": "output",
            "boneio_output": "OUT_01",
            "action_output": "TOGGLE",
        }) is None

    def test_output_with_boneio_id_returns_error(self):
        """A field no action type has is refused, even a left-over one."""
        err = _validate_action_fields({
            "action": "output",
            "boneio_output": "OUT_01",
            "boneio_id": "boneio_remote",
        })
        assert err is not None
        assert "boneio_id" in err

    def test_output_with_remote_device_returns_error(self):
        err = _validate_action_fields({
            "action": "output",
            "boneio_output": "OUT_01",
            "remote_device": "esphome_garage",
        })
        assert err is not None

    # --- cover ---

    def test_valid_cover_action(self):
        assert _validate_action_fields({
            "action": "cover",
            "boneio_cover": "blind_01",
            "action_cover": "TOGGLE",
        }) is None

    # --- mqtt ---

    def test_valid_mqtt_action(self):
        assert _validate_action_fields({
            "action": "mqtt",
            "topic": "home/light/set",
            "action_mqtt_msg": "ON",
        }) is None

    # --- a remote light, through output ---

    def test_valid_output_action_with_light_fields(self):
        assert _validate_action_fields({
            "action": "output",
            "boneio_output": "lamp",
            "action_output": "ON",
            "brightness": 200,
            "transition": "1s",
            "effect": 3,
        }) is None

    @pytest.mark.parametrize("kind", ["remote_output", "remote_cover", "output_over_mqtt", "cover_over_mqtt"])
    def test_the_types_migration_v11_rewrites_are_unknown(self, kind):
        err = _validate_action_fields({"action": kind})
        assert err is not None and kind in err

    # --- shared fields always allowed ---

    def test_shared_fields_preserved_for_all_types(self):
        for action_type, extra in [
            ("output",           {"boneio_output": "OUT_01"}),
            ("cover",            {"boneio_cover": "blind"}),
            ("mqtt",             {"topic": "t", "action_mqtt_msg": "m"}),
        ]:
            action = {
                "action": action_type,
                "min_duration": 500,
                "max_duration": 2000,
                "repeat": True,
                "repeat_interval": "800ms",
                **extra,
            }
            assert _validate_action_fields(action) is None, (
                f"Shared fields should be valid for action type '{action_type}'"
            )

    # --- case insensitive action type ---

    def test_action_type_is_case_insensitive(self):
        assert _validate_action_fields({
            "action": "OUTPUT",
            "boneio_output": "OUT_01",
        }) is None


# ---------------------------------------------------------------------------
# _validate_section_actions
# ---------------------------------------------------------------------------

class TestValidateSectionActions:
    """Tests for _validate_section_actions (full section validation)."""

    def test_empty_section_returns_no_errors(self):
        assert _validate_section_actions("event", []) == []

    def test_valid_event_section_returns_no_errors(self):
        data = [
            {
                "name": "Button_01",
                "boneio_input": "IN_01",
                "actions": {
                    "single": [{"action": "output", "boneio_output": "OUT_01"}],
                    "double": [{"action": "cover", "boneio_cover": "blind"}],
                },
            }
        ]
        assert _validate_section_actions("event", data) == []

    def test_hybrid_action_in_event_section_auto_cleaned(self):
        """Stale fields are auto-stripped by validate_section_actions."""
        action = {
            "action": "output",
            "boneio_output": "led_chr_02",
            "action_output": "TOGGLE",
            "boneio_id": "boneio_led",   # stale field
            "brightness": 255,
            "transition": "1s",
        }
        data = [
            {
                "name": "Potrojny_prawy_kuchnia",
                "boneio_input": "IN_48",
                "actions": {"single": [action]},
            }
        ]
        errors = _validate_section_actions("event", data)
        assert len(errors) == 0
        # Stale field should have been removed from the action dict
        assert "boneio_id" not in action

    def test_multiple_stale_fields_auto_cleaned(self):
        """Multiple actions with stale fields are all auto-cleaned."""
        action1 = {"action": "output", "boneio_output": "d_o", "boneio_id": "x"}
        action2 = {"action": "output", "boneio_output": "OUT_01", "remote_device": "x"}
        action3 = {"action": "cover", "boneio_cover": "blind", "topic": "bad"}
        data = [
            {
                "name": "Btn_A",
                "boneio_input": "IN_01",
                "actions": {"single": [action1, action2]},
            },
            {
                "name": "Btn_B",
                "boneio_input": "IN_02",
                "actions": {"double": [action3]},
            },
        ]
        errors = _validate_section_actions("event", data)
        assert len(errors) == 0
        assert "boneio_id" not in action1
        assert "remote_device" not in action2
        assert "topic" not in action3

    def test_valid_binary_sensor_section(self):
        data = [
            {
                "name": "Sensor_01",
                "boneio_input": "IN_10",
                "actions": {
                    "pressed": [{"action": "output", "boneio_output": "OUT_05"}],
                    "released": [{"action": "mqtt", "topic": "home/t", "action_mqtt_msg": "OFF"}],
                },
            }
        ]
        assert _validate_section_actions("binary_sensor", data) == []

    def test_hybrid_action_in_binary_sensor_section_auto_cleaned(self):
        """Stale fields in binary_sensor section are auto-stripped."""
        action = {
            "action": "cover",
            "boneio_cover": "blind",
            "remote_device": "stale",   # stale field
        }
        data = [
            {
                "name": "PIR_01",
                "boneio_input": "IN_20",
                "actions": {"pressed": [action]},
            }
        ]
        errors = _validate_section_actions("binary_sensor", data)
        assert len(errors) == 0
        assert "remote_device" not in action

    def test_entity_without_actions_key_returns_no_errors(self):
        """Entities with no actions block should not cause errors."""
        data = [{"name": "In_46", "boneio_input": "IN_46"}]
        assert _validate_section_actions("event", data) == []

    def test_entity_with_empty_actions_returns_no_errors(self):
        data = [{"name": "In_47", "boneio_input": "IN_47", "actions": {}}]
        assert _validate_section_actions("event", data) == []

    def test_self_reference_single_condition_rejected(self):
        """Binary sensor referencing its own state in a condition should be rejected."""
        data = [
            {
                "name": "IN_48",
                "boneio_input": "IN_48",
                "actions": {
                    "pressed": [{
                        "action": "output",
                        "boneio_output": "OUT_01",
                        "condition": {
                            "type": "state",
                            "entity": "binary_sensor",
                            "entity_id": "IN_48",
                            "state": "is_on",
                        },
                    }],
                },
            }
        ]
        errors = _validate_section_actions("binary_sensor", data)
        assert len(errors) == 1
        assert "Self-referencing" in errors[0]

    def test_self_reference_in_conditions_list_rejected(self):
        """Self-reference in conditions list (multi-condition) should be rejected."""
        data = [
            {
                "name": "IN_48",
                "boneio_input": "IN_48",
                "actions": {
                    "released": [{
                        "action": "output",
                        "boneio_output": "OUT_02",
                        "conditions": {
                            "mode": "and",
                            "list": [
                                {"type": "time", "after": "08:00", "before": "22:00"},
                                {
                                    "type": "state",
                                    "entity": "binary_sensor",
                                    "entity_id": "IN_48",
                                    "state": "is_off",
                                },
                            ],
                        },
                    }],
                },
            }
        ]
        errors = _validate_section_actions("binary_sensor", data)
        assert len(errors) == 1
        assert "Self-referencing" in errors[0]

    def test_different_entity_id_no_self_reference(self):
        """Referencing a different binary sensor should not be flagged."""
        data = [
            {
                "name": "IN_48",
                "boneio_input": "IN_48",
                "actions": {
                    "pressed": [{
                        "action": "output",
                        "boneio_output": "OUT_01",
                        "condition": {
                            "type": "state",
                            "entity": "binary_sensor",
                            "entity_id": "IN_10",
                            "state": "is_on",
                        },
                    }],
                },
            }
        ]
        errors = _validate_section_actions("binary_sensor", data)
        assert len(errors) == 0

    def test_event_section_no_self_reference_check(self):
        """Event entities should not be checked for self-reference (only binary_sensor)."""
        data = [
            {
                "name": "IN_48",
                "boneio_input": "IN_48",
                "actions": {
                    "single": [{
                        "action": "output",
                        "boneio_output": "OUT_01",
                        "condition": {
                            "type": "state",
                            "entity": "binary_sensor",
                            "entity_id": "IN_48",
                            "state": "is_on",
                        },
                    }],
                },
            }
        ]
        errors = _validate_section_actions("event", data)
        assert len(errors) == 0


# ---------------------------------------------------------------------------
# Delayed execution fields (delay / delay_cancel_on)
# ---------------------------------------------------------------------------

class TestDelayFieldsPreserved:
    """Delay fields are shared fields and must survive save/sanitize.

    Regression: SHARED_FIELDS was missing 'delay' and 'delay_cancel_on', so
    clean_action_fields silently stripped them from every saved action and the
    UI's "delayed execution" setting never reached the YAML.
    """

    def test_clean_keeps_delay_fields(self):
        action = {
            "action": "output",
            "boneio_output": "OUT_24",
            "action_output": "OFF",
            "delay": "2min",
            "delay_cancel_on": ["pressed"],
        }
        removed = _clean_action_fields(action)
        assert removed == []
        assert action["delay"] == "2min"
        assert action["delay_cancel_on"] == ["pressed"]

    def test_validate_accepts_delay_fields(self):
        action = {
            "action": "output",
            "boneio_output": "OUT_24",
            "action_output": "OFF",
            "delay": "2min",
            "delay_cancel_on": ["pressed"],
        }
        assert _validate_action_fields(action) is None

    def test_no_field_of_the_models_is_lost_by_a_save(self):
        from boneio.core.config.models.inputs import _ACTIONS
        from boneio.webui.action_validation import ACTION_ALLOWED_FIELDS, SHARED_FIELDS

        assert _ACTIONS.keys() == ACTION_ALLOWED_FIELDS.keys()
        listed = SHARED_FIELDS.union(*ACTION_ALLOWED_FIELDS.values())
        for kind, model in _ACTIONS.items():
            assert model.model_fields.keys() - listed == set(), kind
            needed = {name for name, field in model.model_fields.items() if field.is_required()}
            assert needed <= SHARED_FIELDS | ACTION_ALLOWED_FIELDS[kind], kind

    def test_section_save_keeps_delay_fields(self):
        data = [
            {
                "name": "Czujka_Bosh_1",
                "boneio_input": "in_46",
                "actions": {
                    "released": [{
                        "action": "output",
                        "boneio_output": "OUT_24",
                        "action_output": "OFF",
                        "delay": "2min",
                        "delay_cancel_on": ["pressed"],
                    }],
                },
            }
        ]
        errors = _validate_section_actions("binary_sensor", data)
        assert errors == []
        saved = data[0]["actions"]["released"][0]
        assert saved["delay"] == "2min"
        assert saved["delay_cancel_on"] == ["pressed"]

    @pytest.mark.parametrize("action_type,extra", [
        ("cover", {"boneio_cover": "cover1", "action_cover": "TILT"}),
    ])
    def test_clean_keeps_restore_tilt(self, action_type, extra):
        action = {"action": action_type, "restore_tilt": True, **extra}
        assert _clean_action_fields(action) == []
        assert action["restore_tilt"] is True


# ---------------------------------------------------------------------------
# sun conditions
# ---------------------------------------------------------------------------

def _entity_with_condition(condition: dict) -> list:
    return [
        {
            "boneio_input": "in_01",
            "actions": {
                "single": [
                    {
                        "action": "output",
                        "boneio_output": "out_01",
                        "action_output": "TOGGLE",
                        "condition": condition,
                    }
                ]
            },
        }
    ]


class TestSunConditionValidation:
    """A sun condition fails open at runtime, so save time is where a
    misconfiguration has to be caught — otherwise the operator gets an action
    that appears to be gated and never is."""

    WINDOW = {"type": "sun", "after": "sunset", "before": "sunrise"}

    def test_a_sun_condition_without_a_location_is_refused(self):
        errors = _validate_section_actions(
            "event", _entity_with_condition(self.WINDOW), has_location=False
        )
        assert len(errors) == 1
        assert "no location is configured" in errors[0]

    def test_a_sun_condition_with_a_location_is_accepted(self):
        assert (
            _validate_section_actions(
                "event", _entity_with_condition(self.WINDOW), has_location=True
            )
            == []
        )

    def test_an_unknown_location_state_does_not_block_the_save(self):
        """None means the caller could not tell; guessing "missing" would
        refuse saves on a device that is configured."""
        assert (
            _validate_section_actions("event", _entity_with_condition(self.WINDOW))
            == []
        )

    def test_other_condition_types_are_unaffected_by_a_missing_location(self):
        condition = {"type": "time", "after": "05:00", "before": "22:00"}
        assert (
            _validate_section_actions(
                "event", _entity_with_condition(condition), has_location=False
            )
            == []
        )

    @pytest.mark.parametrize(
        ("condition", "fragment"),
        [
            ({"type": "sun"}, "empty"),
            ({"type": "sun", "after": "sunset", "phase": "day"}, "mixes"),
            ({"type": "sun", "after": "05:00"}, "Unknown sun anchor"),
            ({"type": "sun", "phase": "magic_hour"}, "Unknown sun phase"),
            ({"type": "sun", "above": 30, "below": 10}, "inverted"),
        ],
    )
    def test_a_malformed_sun_condition_is_refused(self, condition, fragment):
        errors = _validate_section_actions(
            "event", _entity_with_condition(condition), has_location=True
        )
        assert len(errors) == 1
        assert fragment in errors[0]

    def test_a_non_number_elevation_is_left_to_the_schema(self):
        # Compared as it was, "x" >= 10 raised and the save answered 500.
        condition = {"type": "sun", "above": "x", "below": 10}
        assert _validate_section_actions(
            "event", _entity_with_condition(condition), has_location=True
        ) == []

    def test_the_schema_reports_a_non_number_elevation_instead_of_raising(self):
        from boneio.core.config.yaml_util import validate_section

        errors = validate_section(
            "event", _entity_with_condition({"type": "sun", "above": "x", "below": 10}), None
        )
        assert errors and all("above" in e for e in errors)

    def test_a_sun_condition_inside_a_group_is_checked_too(self):
        entity = _entity_with_condition({"type": "time", "after": "05:00"})
        action = entity[0]["actions"]["single"][0]
        del action["condition"]
        action["conditions"] = {
            "mode": "and",
            "list": [
                {"type": "time", "after": "05:00"},
                {"type": "sun", "phase": "magic_hour"},
            ],
        }
        errors = _validate_section_actions("event", entity, has_location=True)
        assert len(errors) == 1
        assert "Unknown sun phase" in errors[0]


class TestVirtualSwitchSelfReference:
    """A switch whose own actions set itself cannot work: the change that would
    run the actions is the one they are trying to make. The runtime guard stops
    the recursion by refusing to act, so the config would load, look right, and
    do half of what it says."""

    def _config(self, target: str) -> str:
        """Two switches named, not id-ed: the ids are made from the names, so
        'Away' is `away` and the self-reference is still detectable."""
        return (
            "boneio:\n  name: T\n"
            "virtual_switch:\n"
            "  - name: Away\n"
            "    actions:\n"
            "      on_turn_on:\n"
            "        - action: virtual_switch\n"
            f"          boneio_virtual_switch: {target}\n"
            '          action_output: "OFF"\n'
            "  - name: Other\n"
        )

    def _load(self, text: str):
        import os
        import tempfile

        from boneio.core.config.yaml_util import load_config_from_file

        directory = tempfile.mkdtemp()
        path = os.path.join(directory, "config.yaml")
        with open(path, "w") as handle:
            handle.write(text)
        return load_config_from_file(config_file=path)

    def test_setting_itself_is_refused(self):
        with pytest.raises(Exception) as excinfo:
            self._load(self._config("away"))
        assert "sets itself" in excinfo.value.reason

    def test_setting_another_switch_is_fine(self):
        config = self._load(self._config("other"))
        assert len(config["virtual_switch"]) == 2


class TestUnknownTargets:
    """An action's target must exist — unless the stored section already had it."""

    @staticmethod
    def _entry(*actions):
        return [{"boneio_input": "in_01", "actions": {"single": list(actions)}}]

    @staticmethod
    def _exists(*known):
        return lambda target: target in known

    def test_a_new_action_on_a_missing_output_is_reported(self):
        from boneio.webui.action_validation import unknown_targets

        data = self._entry({"action": "output", "boneio_output": "OUT_99"})
        assert unknown_targets("event", data, [], self._exists()) == [
            "event[0].actions.single[0].boneio_output: no output or output group 'OUT_99'; one on another device needs a remote_outputs entry first, saved (a proposal counts once approved)"
        ]

    def test_a_missing_cover_says_how_a_remote_one_comes_to_exist(self):
        from boneio.webui.action_validation import unknown_targets

        data = self._entry({"action": "cover", "boneio_cover": "roleta"})
        (error,) = unknown_targets("event", data, [], self._exists())
        assert "no cover 'roleta'" in error and "remote_outputs entry first" in error and "approved" in error

    def test_an_existing_target_passes(self):
        from boneio.webui.action_validation import unknown_targets

        data = self._entry({"action": "cover", "boneio_cover": "blind"})
        assert unknown_targets("event", data, [], self._exists(("cover", "blind"))) == []

    def test_a_dangling_target_already_stored_is_let_through(self):
        from boneio.webui.action_validation import unknown_targets

        data = self._entry({"action": "output", "boneio_output": "OUT_99"})
        assert unknown_targets("event", data, data, self._exists()) == []

    def test_topics_are_not_checked(self):
        from boneio.webui.action_validation import unknown_targets

        data = self._entry({"action": "mqtt", "topic": "t", "action_mqtt_msg": "m"})
        assert unknown_targets("event", data, [], self._exists()) == []

    def test_the_running_manager_is_asked(self):
        from types import SimpleNamespace

        from boneio.webui.action_validation import target_check

        manager = SimpleNamespace(
            outputs=SimpleNamespace(
                get_output=lambda i: i == "OUT_01" or None,
                get_output_group=lambda i: i == "all_lights" or None,
            ),
            covers=SimpleNamespace(get_controllable=lambda i: None),
            virtual_switches=SimpleNamespace(get=lambda i: i == "away" or None),
        )
        exists = target_check(manager)
        assert exists(("output", "OUT_01")) and exists(("output", "all_lights"))
        assert not exists(("output", "OUT_99")) and not exists(("cover", "blind"))
        assert exists(("virtual_switch", "away"))


class TestHoldLimits:
    """A save does not bring in an action whose limits leave it no moment to run in."""

    @staticmethod
    def _entry(*actions, click="long", **more):
        return [{"id": "btn", "actions": {click: [{"action": "output", "boneio_output": "a", **a} for a in actions]}, **more}]

    @pytest.mark.parametrize("click", ["long", "double_then_long", "single_then_long"])
    @pytest.mark.parametrize("limits", [(3000, 2000), (3000, 3000), ("3s", 2000), ("3s", "2s")])
    def test_a_new_one_is_refused(self, click, limits):
        shortest, longest = limits
        (error,) = hold_limit_errors("event", self._entry({}, {"min_duration": shortest, "max_duration": longest}, click=click), [])
        assert error.startswith(f"event[0].actions.{click}[1]: min_duration (3000 ms) has to be below max_duration (")

    @pytest.mark.parametrize("limits", [
        {"min_duration": 2000, "max_duration": 3000}, {"min_duration": 2000}, {"max_duration": 5}, {},
        {"min_duration": 2000, "max_duration": 0}, {"min_duration": None, "max_duration": None},
        {"min_duration": "abc", "max_duration": 5},  # the model refuses it
    ])
    def test_one_that_can_run_passes(self, limits):
        assert hold_limit_errors("event", self._entry(limits), []) == []

    def test_where_no_limit_applies_none_is_checked(self):
        bad = {"min_duration": 3000, "max_duration": 2000}
        assert hold_limit_errors("event", self._entry(bad, click="single"), []) == []
        assert hold_limit_errors("remote_inputs", self._entry(bad, remote_source="can"), []) == []
        assert len(hold_limit_errors("remote_inputs", self._entry(bad, remote_source="mqtt"), [])) == 1

    def test_an_old_one_passes_as_it_is_and_not_changed(self):
        """Stored it may have the defaults of a start in it, and durations read."""
        old = {"min_duration": 3000, "max_duration": 2000, "delay": "2s"}
        stored = models.load("event", self._entry(old))
        moved = self._entry({}, old)
        assert hold_limit_errors("event", moved, stored) == hold_limit_errors("event", stored, moved) == []
        assert len(hold_limit_errors("event", self._entry({**old, "delay": "3s"}), stored)) == 1
        assert len(hold_limit_errors("event", self._entry({**old, "max_duration": 1000}), stored)) == 1

