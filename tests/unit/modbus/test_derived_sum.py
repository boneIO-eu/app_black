"""An additional sensor with ``"operation": "sum"`` adds up its source registers."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from boneio.modbus.client import Modbus
from boneio.modbus.definition import load_definition
from tests.unit.modbus.test_modbus_coils import _coordinator


def _sofar(model: str = "sofar"):
    d = load_definition(model)
    coordinator = _coordinator([b.model_dump() for b in d.registers_base])
    coordinator._definition = d
    coordinator._additional_entities_by_name = {}
    coordinator._additional_entities_by_source_name = {}
    coordinator._entity_visibility = {}
    coordinator._modbus.decode_value = lambda payload, value_type: Modbus.decode_value(None, payload, value_type)
    coordinator.__init_derived_sensors__()
    return coordinator


def _read_block(coordinator, base: int, words: dict[int, int]) -> dict:
    """Run one read of a block the way the poll loop does; return its payload."""
    index = next(i for i, b in enumerate(coordinator._definition.registers_base) if b.base == base)
    block = coordinator._definition.registers_base[index]
    values = SimpleNamespace(registers=[words.get(base + i, 0) for i in range(block.length)])
    output = {}
    for sensor in coordinator._modbus_entities[index].values():
        output.update(coordinator._update_sensor_and_derived(sensor, values, timestamp=1.0))
    return output


def test_sofar_totals_exist_and_publish_on_their_block():
    totals = _sofar()._additional_entities_by_name
    assert {"ac_current_total", "dc_current_total", "dc_power_total"} <= totals.keys()
    assert totals["ac_current_total"].base_address == 1156
    assert totals["dc_power_total"].base_address == 1412


def test_sum_adds_the_sources_and_is_unknown_while_one_is():
    coordinator = _sofar()
    # L1..L3 current in hundredths of an amp at 1166, 1177, 1188.
    output = _read_block(coordinator, 1156, {1166: 150, 1177: 250, 1188: 100})
    assert output["ac_current_total"] == pytest.approx(5.0)

    coordinator._modbus.decode_value = lambda payload, value_type: 1 / 0
    output = _read_block(coordinator, 1156, {})
    assert output["ac_current_total"] is None


def test_sum_does_not_take_the_visibility_of_a_source():
    coordinator = _sofar()
    coordinator._entity_visibility = {"l1_current": {"ha": False}}
    registers = coordinator._registers_by_name
    registers["l3_current"] = registers["l3_current"].model_copy(update={"hidden": True})
    total = coordinator._additional_entities_by_name["ac_current_total"]

    assert coordinator.visible(total, "panel")
    assert coordinator.visible(total, "ha")


@pytest.mark.parametrize("model", ["deye-hybrid-3p-lv", "deye-hybrid-3p-hv", "deye-hybrid-1p", "deye-hybrid-1p-x10"])
def test_deye_pv_power_is_the_sum_of_the_strings(model):
    coordinator = _sofar(model)
    entities = {name: e for block in coordinator._modbus_entities for name, e in block.items()}
    strings = [entities[f"pv{i}power"] for i in range(1, 5)]
    total = coordinator._additional_entities_by_name["pvpower"]

    output = _read_block(coordinator, total.base_address, {strings[0].address: 150, strings[1].address: 50})

    assert output["pvpower"] == strings[0].get_value() + strings[1].get_value() > 0
    # PV3 and PV4 are hidden by default; the total of all strings is not.
    assert coordinator.visible(total, "ha")
