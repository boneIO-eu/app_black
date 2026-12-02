"""The CAN examples load, and the master one shows an Edge Input 4."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from boneio.core.config.yaml_util import load_config_from_file

EXAMPLES = Path(__file__).parents[4] / "boneio" / "example_config"


def load(name: str, tmp_path: Path) -> dict:
    """Load an example; its !include of board files it does not ship is dropped."""
    text = (EXAMPLES / name).read_text(encoding="utf-8")
    text = re.sub(r"^(\w+): !include .*$", "", text, flags=re.M)
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return load_config_from_file(str(path))


@pytest.mark.parametrize("name", ["can_master.yaml", "can_slave.yaml"])
def test_can_example_loads(name, tmp_path):
    assert load(name, tmp_path)["can"]["enabled"] is True


def test_master_example_has_an_edge_input4(tmp_path):
    config = load("can_master.yaml", tmp_path)
    (device,) = [d for d in config["remote_devices"] if d["protocol"] == "can"]
    assert device["device_type"] == "edge_input4"
    assert {i["input_id"] for i in config["remote_inputs"] if i["device_id"] == device["id"]} >= {"1"}


def test_slave_example_names_its_master(tmp_path):
    assert load("can_slave.yaml", tmp_path)["can"]["master_node_id"] == 1
