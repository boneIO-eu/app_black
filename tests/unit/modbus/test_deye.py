"""Deye three-phase hybrid inverters, LV (SG04LP3/SG05LP3) and HV (SG01HP3/SG02HP3).

The map follows the ESPHome Deye configuration by Lewa-Reka. Energy totals
store the low word first, writes go as FC16, and the HV models scale battery
voltage, battery power, PV power and the power settings differently.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from boneio.modbus.client import Modbus
from boneio.modbus.coordinator import ModbusCoordinator
from boneio.modbus.definition import load_definition
from tests.unit.modbus.test_modbus_coils import _coordinator

MODELS = ["deye-hybrid-3p-lv", "deye-hybrid-3p-hv"]


def _deye(model: str) -> ModbusCoordinator:
    d = load_definition(model)
    coordinator = _coordinator([b.model_dump() for b in d.registers_base])
    coordinator._definition = d
    coordinator._modbus.decode_value = lambda payload, value_type: Modbus.decode_value(None, payload, value_type)
    return coordinator


def _entities(coordinator) -> dict:
    return {name: e for block in coordinator._modbus_entities for name, e in block.items()}


def _read(coordinator, name: str, words: dict[int, int]):
    """Decode one entity from a block read in which ``words`` maps address to raw word."""
    entity = _entities(coordinator)[name]
    block = next(b for b in coordinator._definition.registers_base if b.base == entity.base_address)
    registers = [words.get(block.base + i, 0) for i in range(block.length)]
    coordinator._update_sensor_and_derived(entity, SimpleNamespace(registers=registers), timestamp=1.0)
    return entity.get_value()


@pytest.mark.parametrize("model", MODELS)
async def test_writes_go_as_fc16(model):
    coordinator = _deye(model)
    entity = _entities(coordinator)["solarsellstate"]

    await ModbusCoordinator.write_register(coordinator, value=1, entity=entity)

    coordinator._modbus.write_register.assert_awaited_once_with(unit=1, address=145, value=1, multiple=True)


@pytest.mark.parametrize("model", MODELS)
def test_energy_total_reads_the_low_word_first(model):
    # 100000 tenths of a kWh: low word 0x86A0 at 534, high word 1 at 535.
    assert _read(_deye(model), "totalpvproduction", {534: 0x86A0, 535: 0x0001}) == 10000.0


@pytest.mark.parametrize(("raw", "celsius"), [(1250, 25.0), (900, -10.0)])
def test_temperatures_carry_a_thousand_offset(raw, celsius):
    assert _read(_deye("deye-hybrid-3p-lv"), "batterytemperature", {586: raw}) == celsius


@pytest.mark.parametrize(("name", "state"), [("acinverterrelay", 1), ("acgridrelay", 1), ("acgeneratorrelay", 0)])
def test_relays_are_bits_of_one_status_word(name, state):
    assert _read(_deye("deye-hybrid-3p-lv"), name, {552: 0b0101}) == state


@pytest.mark.parametrize(
    ("name", "words", "lv", "hv"),
    [
        ("pv1power", {672: 150}, 150, 1500),
        ("batterypower", {590: 0xFF9C}, -100, -1000),
        ("batteryvoltage", {587: 4000}, 40.0, 400.0),
    ],
)
def test_hv_models_scale_power_and_battery_voltage(name, words, lv, hv):
    assert _read(_deye("deye-hybrid-3p-lv"), name, words) == pytest.approx(lv)
    assert _read(_deye("deye-hybrid-3p-hv"), name, words) == pytest.approx(hv)


def test_hv_power_settings_are_tens_of_watts():
    lv, hv = (_entities(_deye(m))["maxsellpower"] for m in MODELS)
    assert lv.encode_value(5000) == 5000
    assert hv.encode_value(5000) == 500


@pytest.mark.parametrize("model", MODELS)
def test_controls_sit_at_the_documented_registers(model):
    regs = {r.decoded_name: r for b in load_definition(model).registers_base for r in b.registers}
    assert {n: regs[n].address for n in ("systemworkmodevalue", "solarsellstate", "maxsellpower", "batterygridchargingstate")} == {
        "systemworkmodevalue": 142,
        "solarsellstate": 145,
        "maxsellpower": 143,
        "batterygridchargingstate": 130,
    }
    assert regs["systemworkmodevalue"].x_mapping == {"0": "Selling First", "1": "Zero Export To Load", "2": "Zero Export To CT"}
    assert regs["gridpower"].address == 625 and regs["batterysoc"].address == 588


@pytest.mark.parametrize(("model", "top"), [("deye-hybrid-3p-lv", 20000), ("deye-hybrid-3p-hv", 50000)])
def test_power_limits_have_a_max_or_home_assistant_stops_at_100(model, top):
    regs = {r.decoded_name: r for b in load_definition(model).registers_base for r in b.registers}
    for name in ("maxsellpower", "maxsolarpower"):
        assert (regs[name].min, regs[name].max) == (0, top)
    assert all(r.max is not None for r in regs.values() if r.entity_type == "writeable_sensor")
