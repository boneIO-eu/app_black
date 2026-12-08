"""The _R value types put the low word first; bytes within a word stay big-endian.

That is how ESPHome reads U_DWORD_R and how Deye inverters store their
energy totals: registers [0x1234, 0x0001] mean 0x0001_1234.
"""

from types import SimpleNamespace

import pytest

from boneio.modbus.client import Modbus
from boneio.modbus.definition import DeviceDefinition
from boneio.modbus.simulator import _decode, _start_words


@pytest.mark.parametrize(
    ("value_type", "words", "value"),
    [
        ("U_DWORD_R", [0x1234, 0x0001], 0x0001_1234),
        ("U_DWORD_R", [0x1234, 0x0000], 0x1234),
        ("S_DWORD_R", [0xFFFE, 0xFFFF], -2),
        ("U_DWORD", [0x0001, 0x1234], 0x0001_1234),
        ("U_QWORD_R", [4, 3, 2, 1], 0x0001_0002_0003_0004),
        ("FP32_R", [0x0000, 0x3FC0], 1.5),
    ],
)
def test_words_decode_low_word_first(value_type, words, value):
    assert Modbus.decode_value(None, words, value_type) == value


@pytest.mark.parametrize("value_type", ["U_DWORD_R", "S_DWORD_R", "U_DWORD"])
def test_simulator_round_trips_the_same_words(value_type):
    register = SimpleNamespace(value_type=value_type, filters=[])
    words = _start_words(register, 70000)
    assert Modbus.decode_value(None, words, value_type) == 70000
    assert _decode(register, words) == 70000


def test_definitions_accept_the_r_types():
    block = {"base": 0, "length": 2, "registers": [{"name": "Total", "address": 0, "value_type": "U_DWORD_R"}]}
    definition = DeviceDefinition.model_validate(
        {"model": "m", "manufacturer": "x", "description": "", "category": "inverters",
         "default_address": 1, "default_update_interval": "10s", "registers_base": [block]}
    )
    assert definition.registers_base[0].registers[0].value_type == "U_DWORD_R"
