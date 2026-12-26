import pytest
from pydantic import ValidationError

from boneio.modbus.definition import DeviceDefinition, device_models, load_definition


def _minimal():
    return {
        "model": "x",
        "manufacturer": "m",
        "description": "d",
        "category": "other",
        "default_address": 1,
        "default_update_interval": "60s",
        "registers_base": [
            {
                "base": 0,
                "length": 2,
                "registers": [{"name": "A B", "address": 0, "value_type": "U_WORD"}],
            }
        ],
    }


@pytest.mark.parametrize("model", device_models())
def test_every_device_file_validates(model):
    load_definition(model)


def test_block_without_register_type_reads_input_registers():
    sdm = load_definition("sdm630")
    assert next(b for b in sdm.registers_base if b.base == 342).register_type == "input"


def test_additional_entity_without_entity_type_is_a_sensor():
    (e,) = load_definition("liquid-sensor").additional_entities
    assert e.entity_type == "sensor" and e.formula


def test_unknown_key_is_rejected():
    with pytest.raises(ValidationError):
        DeviceDefinition.model_validate({**_minimal(), "registers_bsae": []})


def test_register_defaults_and_decoded_name():
    (r,) = DeviceDefinition.model_validate(_minimal()).registers_base[0].registers
    assert r.entity_type == "sensor" and r.decoded_name == "ab"
    assert r.ha_filter == "round(2)" and not r.hidden and not r.confirm


def test_button_and_new_fields():
    d = _minimal()
    d["registers_base"][0]["optional"] = True
    d["registers_base"][0]["registers"].append(
        {"name": "Go", "address": 1, "value_type": "U_WORD", "entity_type": "button"}
    )
    m = DeviceDefinition.model_validate(d)
    assert m.registers_base[0].registers[1].write_value == 1
    assert m.registers_base[0].optional


def _key(name):
    return name.replace("_", "").lower()


_KNOWN_BAD: set[str] = set()


@pytest.mark.parametrize(
    "model",
    [
        pytest.param(m, marks=pytest.mark.xfail(strict=True, reason="known data gaps"))
        if m in _KNOWN_BAD
        else m
        for m in device_models()
    ],
)
def test_names_sources_and_addresses_are_consistent(model):
    d = load_definition(model)
    names = [r.decoded_name for b in d.registers_base for r in b.registers]
    assert len(names) == len(set(names))
    for b in d.registers_base:
        for r in b.registers:
            assert b.base <= r.address < b.base + b.length
    keys = {_key(n) for n in names}
    for a in d.additional_entities:
        # A shared name is a shared MQTT key and a command that finds the register.
        assert a.name.replace(" ", "").lower() not in keys, a.name
        for src in [a.source] if isinstance(a.source, str) else a.source:
            assert _key(src) in keys


_WORDS = {"FP32": 2, "U_DWORD": 2, "S_DWORD": 2, "U_DWORD_R": 2, "S_DWORD_R": 2, "U_WORD": 1, "S_WORD": 1}


@pytest.mark.parametrize("model", device_models())
def test_registers_fit_inside_their_block_with_their_width(model):
    for b in load_definition(model).registers_base:
        for r in b.registers:
            assert r.address + _WORDS[r.value_type] <= b.base + b.length, (b.base, r.name)


_HEAT_PUMPS = [m for m in device_models() if load_definition(m).heat_pump]


def test_lg_and_kaisai_have_heat_pump_sections():
    assert {"lg-therma-v-r290", "kaisai-phnix"} <= set(_HEAT_PUMPS)
    assert load_definition("lg-therma-v-r290").heat_pump.scheme == "lg_therma"
    assert load_definition("kaisai-phnix").heat_pump.scheme == "phnix"


@pytest.mark.parametrize("model", _HEAT_PUMPS)
def test_heat_pump_roles_point_at_existing_entities(model):
    # validation runs on load; re-validate the raw dump to be sure it is not cached away
    DeviceDefinition.model_validate(load_definition(model).model_dump())


def _kaisai():
    return load_definition("kaisai-phnix").model_dump()


def test_missing_required_role_is_rejected():
    d = _kaisai()
    del d["heat_pump"]["roles"]["power"]
    with pytest.raises(ValidationError, match="missing roles"):
        DeviceDefinition.model_validate(d)


def test_phnix_compressor_is_optional():
    assert "compressor" not in _kaisai()["heat_pump"]["roles"]


@pytest.mark.parametrize(
    "role, name",
    [
        ("power", "Power"),  # register, not the derived switch
        ("mode", "Mode select"),  # derived select carries labels
        ("supply", "Power state"),  # binary register under a numeric role
        ("compressor", "Compressor frequency"),  # numeric register under a binary role
        ("heating_target", "No such entity"),
        ("mode", "Operating state"),  # text_sensor only allowed for the *_state/cycle roles
    ],
)
def test_role_of_wrong_kind_or_unknown_entity_is_rejected(role, name):
    d = _kaisai()
    d["heat_pump"]["roles"][role] = name
    with pytest.raises(ValidationError):
        DeviceDefinition.model_validate(d)


def test_unknown_role_is_rejected():
    d = _kaisai()
    d["heat_pump"]["roles"]["powr"] = "Power switch"
    with pytest.raises(ValidationError, match="unknown role"):
        DeviceDefinition.model_validate(d)


@pytest.mark.parametrize("name", ["r4dcb08", "n4dsc08"])
def test_a_temperature_module_is_not_described_as_a_relay(name):
    r4 = load_definition(name)
    assert {r.device_class for b in r4.registers_base for r in b.registers} == {"temperature"}
    assert "relay" not in f"{r4.model} {r4.description}".lower()


@pytest.mark.parametrize("text, what", [
    ('{\n  "model": "OR-WE-517" \n  "manufacturer": "ORNO"}', "Expecting ',' delimiter: line 3 column 3 (char 28)"),
    ('{"model": "OR-WE-517"}', "it does not hold what a definition does"),
])
def test_a_changed_definition_file_is_named(tmp_path, monkeypatch, text, what):
    """The file comes with the application: the person hears which one it is and what helps, and a start goes on."""
    from boneio.exceptions import StartErrors, goes_on, reason_of
    from boneio.modbus import definition

    (tmp_path / "energy_meters").mkdir()
    (tmp_path / "energy_meters" / "broken-meter.json").write_text(text)
    monkeypatch.setattr(definition, "DEVICES_DIR", tmp_path)
    with pytest.raises(ValueError) as caught:
        definition.load_definition("broken-meter")
    assert goes_on(caught.value, StartErrors())
    assert reason_of(caught.value, "modbus device 'meter'") == (
        "modbus device 'meter': the definition file energy_meters/broken-meter.json was changed or damaged on this "
        f"controller ({what}): install this version of the application again")
