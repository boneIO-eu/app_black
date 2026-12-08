"""Deye single-phase hybrid inverters (SG0xLP1), in watts and in tens of watts.

Register 54, AC power ratio, says whether the grid, external CT and load
powers count watts or tens of watts; at 10 the battery current also counts
tenths of an ampere instead of hundredths. It is fixed per model, so there are
two definitions and the ratio is shown for the user to pick the right one.
"""

from __future__ import annotations

import pytest

from boneio.modbus.coordinator import ModbusCoordinator
from boneio.modbus.definition import load_definition
from tests.unit.modbus.test_deye import _deye, _entities, _read

MODELS = ["deye-hybrid-1p", "deye-hybrid-1p-x10"]


@pytest.mark.parametrize(
    ("name", "words", "watts", "tens"),
    [
        ("gridpower", {169: 0xFF9C}, -100, -1000),
        ("loadpower", {178: 250}, 250, 2500),
        ("externalctpower", {172: 30}, 30, 300),
        ("batterycurrent", {191: 0xFF38}, -2.0, -20.0),
        ("outputpower", {175: 400}, 400, 400),
        ("batterypower", {190: 500}, 500, 500),
    ],
)
def test_x10_model_scales_ac_power_and_battery_current(name, words, watts, tens):
    assert _read(_deye("deye-hybrid-1p"), name, words) == pytest.approx(watts)
    assert _read(_deye("deye-hybrid-1p-x10"), name, words) == pytest.approx(tens)


@pytest.mark.parametrize("model", MODELS)
def test_ac_power_ratio_is_shown_to_pick_the_definition(model):
    assert _read(_deye(model), "acpowerratio", {54: 10}) == 10


@pytest.mark.parametrize("model", MODELS)
def test_energy_total_reads_the_low_word_first(model):
    assert _read(_deye(model), "totalpvproduction", {96: 0x86A0, 97: 0x0001}) == 10000.0


@pytest.mark.parametrize("model", MODELS)
async def test_writes_go_as_fc16(model):
    coordinator = _deye(model)
    entity = _entities(coordinator)["solarsellstate"]

    await ModbusCoordinator.write_register(coordinator, value=1, entity=entity)

    coordinator._modbus.write_register.assert_awaited_once_with(unit=1, address=247, value=1, multiple=True)


@pytest.mark.parametrize("model", MODELS)
def test_controls_sit_at_the_documented_registers(model):
    regs = {r.decoded_name: r for b in load_definition(model).registers_base for r in b.registers}
    assert {n: regs[n].address for n in ("systemworkmodevalue", "energymanagementpriorityvalue", "maxsellpower", "batterygridchargingstate", "batteryshutdownsoc")} == {
        "systemworkmodevalue": 244,
        "energymanagementpriorityvalue": 243,
        "maxsellpower": 245,
        "batterygridchargingstate": 232,
        "batteryshutdownsoc": 217,
    }
    assert all(r.max is not None for r in regs.values() if r.entity_type == "writeable_sensor")
