"""Area names as Home Assistant compares them, new area ids, and the configuration entry behind a device."""

from __future__ import annotations

import pytest

from boneio.core.config.models.misc import Area
from boneio.core.config.yaml_util import edit_config_section, load_yaml_file
from boneio.core.native_api.areas import (
    MAX_AREA_NAME,
    clean_name,
    entry_id,
    find_area,
    new_area_id,
    normalize,
    target_of,
)
from boneio.core.native_api.entities import describe
from boneio.integration.homeassistant import ha_event_availabilty_message


def test_case_and_ascii_spaces_are_ignored_and_nothing_else():
    assert normalize("Salon Duży") == normalize("salonduży") == normalize("SALON  DUŻY")
    assert normalize("Salon\u00a0Duży") != normalize("Salon Duży")
    assert normalize("Lazienka") != normalize("Łazienka")
    assert normalize("Straße") == normalize("STRASSE")
    assert normalize("Salon\tDuży") != normalize("Salon Duży")


def test_the_first_of_two_equal_areas_wins():
    areas = [{"id": "a", "name": "Salon"}, {"id": "b", "name": "salon"}, {"id": "c", "name": "Kuchnia"}]
    assert find_area(areas, "SALON") is areas[0]
    assert find_area(areas, "Kuch nia") is areas[2]
    assert find_area(areas, "Łazienka") is None
    assert find_area([], "Salon") is None


@pytest.mark.parametrize(("name", "expected"), [
    ("Łazienka", "lazienka"), ("Pokój Gościnny", "pokoj_goscinny"), ("🛁", "area"), ("  x  ", "x"),
])
def test_new_ids_are_valid_and_never_empty(name, expected):
    made = new_area_id([], name)
    assert made == expected
    Area(**{"id": made, "name": name})


def test_a_clashing_id_gets_a_suffix():
    areas = [{"id": new_area_id([], "Lazienka"), "name": "Lazienka"}]
    second = new_area_id(areas, "Łazienka")
    areas.append({"id": second, "name": "Łazienka"})
    assert [a["id"] for a in areas] == ["lazienka", "lazienka_2"]
    assert new_area_id(areas, "lazienka!") == "lazienka_3"
    assert new_area_id([{"id": "area", "name": "x"}], "🛁") == "area_2"


@pytest.mark.parametrize("raw", [
    "", "   ", "x" * (MAX_AREA_NAME + 1), "a\nb", "a\tb", "a\x00b", "a\u2028b", "a\u2029b", "a\ud800b",
    3, None, ["Salon"], {"name": "Salon"},
])
def test_bad_names_are_refused(raw):
    assert clean_name(raw) is None


def test_good_names_are_kept_stripped():
    assert clean_name("  Salon  ") == "Salon"
    assert clean_name("x" * MAX_AREA_NAME) == "x" * MAX_AREA_NAME
    assert clean_name("👨‍👩‍👧 room") == "👨‍👩‍👧 room"


@pytest.mark.parametrize("name", [
    "yes", "null", "123", "Salon: duży", "# not a comment", "'quoted'", '"double"', "a  b", "Łazienka", "🛁",
    "- dash", "&anchor", "*alias", "!secret x", "{flow}", "[list]", "%percent", "@at", "`tick`", "x" * 100,
])
def test_every_accepted_name_reads_back_as_written(tmp_path, name):
    config = tmp_path / "config.yaml"
    config.write_text("areas:\n- id: salon\n  name: Salon\n", encoding="utf-8")
    accepted = clean_name(name)
    assert accepted is not None

    def add(data):
        data["areas"].append({"id": "new", "name": accepted})
        return "areas", None

    edit_config_section(str(config), add)
    assert load_yaml_file(str(config))["areas"][1] == {"id": "new", "name": accepted}


def _entities(catalogue, helper, *names, extra=()):
    return [describe(*catalogue[name], helper) for name in names] + [describe(p, d, helper) for p, d in extra]


def test_targets_are_found_by_device_and_unsupported_ones_named(catalogue, helper):
    event_area = ("event", ha_event_availabilty_message(id="in3", name="Bell", config_helper=helper, area="salon"))
    entities = _entities(
        catalogue, helper,
        "switch_output", "duration", "group_light", "cover_tilt", "binary_input_area", "event_input",
        "can_module_input", "can_output_led", "can_cover_tilt", "modbus_sensor", "climate", "irrigation_main",
        "cpu", "energy",
        extra=[event_area],
    )
    devices = {e.public["id"]: e.device["id"] for e in entities}
    serial = helper.serial_number

    assert target_of(entities, f"{serial}_output_out1") == ("output", "output", "out1")
    assert target_of(entities, devices[catalogue["group_light"][1]["unique_id"]]) == (
        "group", "output_group", catalogue["group_light"][1]["_boneio"]["id"])
    assert target_of(entities, f"{serial}_cover_c2") == ("cover", "cover", "c2")
    assert target_of(entities, f"{serial}_input_in2") == ("input", "binary_sensor", "in2")
    assert target_of(entities, f"{serial}_input_in3") == ("input", "event", "in3")
    for unsupported in (
        serial,                                                    # the controller, which the inputs without an area are on
        devices[catalogue["modbus_sensor"][1]["unique_id"]],       # a Modbus device
        devices[catalogue["can_output_led"][1]["unique_id"]],      # a child of a CAN device
        devices[catalogue["can_module_input"][1]["unique_id"]],    # a CAN input module
        devices[catalogue["climate"][1]["unique_id"]],             # a template
        devices[catalogue["irrigation_main"][1]["unique_id"]],     # irrigation
    ):
        assert target_of(entities, unsupported) == "unsupported", unsupported
    can_slave = next(e.via["id"] for e in entities if e.via is not None)
    assert target_of(entities, can_slave) == "unsupported"
    assert target_of(entities, f"{serial}_input_in1") is None
    assert target_of(entities, "nothing_at_all") is None


@pytest.mark.parametrize(("section", "entry", "expected"), [
    ("output", {"id": "Out 1", "name": "Lamp", "boneio_output": "OUT01"}, "Out 1"),
    ("output", {"boneio_output": "OUT01", "name": "Lamp"}, "OUT01"),
    ("output", {"name": "Łazienka Lampa"}, "ŁazienkaLampa"),
    ("output", {"name": "Pokój Duży"}, "PokojDuzy"),
    ("output", {"kind": "gpio"}, None),
    ("output_group", {"id": "Grupa Salon", "outputs": []}, "grupa_salon"),
    ("output_group", {"id": "Zażółć!", "outputs": []}, "zazoc"),
    ("cover", {"id": "Roleta Duża", "open_relay": "a", "close_relay": "b"}, "RoletaDuza"),
    ("cover", {"open_relay": "Out 1", "close_relay": "OUT2"}, "cover_out_1_out2"),
    ("event", {"id": 7, "boneio_input": "IN01"}, "7"),
    ("event", {"boneio_input": "IN01", "pin": "P8_7"}, "in01"),
    ("binary_sensor", {"pin": "P8_7"}, "P8_7"),
    ("binary_sensor", {"name": "nothing to go by"}, None),
    ("output", "not an entry", None),
])
def test_an_entrys_id_is_the_one_its_manager_registers_it_under(section, entry, expected):
    assert entry_id(section, entry) == expected
