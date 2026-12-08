"""Devices that refuse FC06 get each register write as a one-word FC16.

Deye hybrid inverters answer FC06 with an exception; every write in the
ESPHome Deye configuration uses ``use_write_multiple``.
"""

from __future__ import annotations

import pytest

from boneio.core.utils.filter import Filter
from tests.unit.modbus.definitions import definition
from tests.unit.modbus.test_modbus_coils import _coordinator, _relay, modbus  # noqa: F401


@pytest.mark.parametrize(("value", "word"), [(7, 7), (-3, 65533), (65535, 65535)])
def test_multiple_write_sends_one_word_with_fc16(modbus, value, word):  # noqa: F811
    assert modbus.write_register_blocking(unit=1, address=143, value=value, multiple=True) is not None

    modbus._client.write_registers.assert_called_once_with(
        address=143, values=[word], device_id=1, no_response_expected=False
    )
    modbus._client.write_register.assert_not_called()


def test_multiple_write_that_does_not_fit_a_word_is_refused(modbus):  # noqa: F811
    assert modbus.write_register_blocking(unit=1, address=143, value=70000, multiple=True) is None

    modbus._client.write_registers.assert_not_called()


@pytest.mark.parametrize(("write_multiple", "expected"), [(True, {"multiple": True}), (False, {"coil": False})])
async def test_coordinator_writes_fc16_when_the_definition_asks(write_multiple, expected):
    blocks = [{"base": 0, "length": 1, "register_type": "holding", "registers": [_relay(0)]}]
    coordinator = _coordinator(blocks)
    coordinator._definition = definition(blocks, write_multiple=write_multiple)
    (entity,) = coordinator._modbus_entities[0].values()

    await coordinator.write_register(value=1, entity=entity)

    coordinator._modbus.write_register.assert_awaited_once_with(unit=1, address=0, value=1, **expected)


@pytest.mark.parametrize(("raw", "bit", "state"), [(0b0100, 2, 1), (0b0100, 0, 0), (0b0101, 0, 1), (0xFFFF, 15, 1)])
def test_bit_filter_reads_one_bit(raw, bit, state):
    assert Filter()._apply_filters(raw, [{"bit": bit}]) == state
