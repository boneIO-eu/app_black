"""CAN routes for the Diagnostics panel and adding a found Edge Input 4."""

from __future__ import annotations

import asyncio
import copy
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from boneio.core.auth.models import Role
from boneio.core.manager.canopen import CANopenManager
from boneio.core.remote.can import EdgeInput4Device
from boneio.hardware.can.description import DescribedInput, DescribedOutput, SlaveDescription
from boneio.hardware.can.node import NodeKind
from boneio.webui.middleware.policy import role_allows
from boneio.webui.routes import can as can_routes
from boneio.webui.routes import config_core, remote_add
from boneio.webui.routes import proposals as proposal_routes

BONEIO = {"config_version": 8, "name": "test", "version": 1.1, "device_type": "24x16A"}


def canopen_with_module(configured: bool = False) -> tuple[CANopenManager, MagicMock]:
    manager = MagicMock()
    devices = {"ein4_x": EdgeInput4Device(id="ein4_x", name="X", serial=0xA83C6B64)} if configured else {}
    manager.remote_devices.get_all_devices.return_value = devices
    mgr = CANopenManager(manager=manager, config={"enabled": True, "node_id": 1, "mode": "master"})
    mgr._enabled = True
    mgr._on_heartbeat(3, "OPERATIONAL")
    mgr._on_heartbeat(7, "OPERATIONAL")
    node = mgr.nodes[3]
    node.serial, node.heartbeat_ms, node.input_states, node.fw_version = "a83c6b64", 1000, [0, 0, 0, 0], "0.1"
    mgr._set_kind(node, NodeKind.EDGE_INPUT4)
    mgr.nodes[7].kind = NodeKind.BLACK
    mgr._record("assigned", serial="a83c6b64", node_id=3)
    manager.canopen = mgr
    return mgr, manager


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(CANopenManager, "is_enabled", property(lambda self: True))
    app = FastAPI()
    app.include_router(can_routes.router)
    return app


def test_nodes_shape(client):
    mgr, manager = canopen_with_module()
    client.dependency_overrides[can_routes.get_manager] = lambda: manager
    data = TestClient(client).get("/api/can/nodes").json()
    by_id = {n["node_id"]: n for n in data["nodes"]}
    assert by_id[3]["kind"] == "edge_input4"
    assert by_id[3]["serial"] == "a83c6b64"
    assert by_id[3]["configured"] is False and by_id[3]["device_id"] is None
    assert by_id[3]["online"] is True and by_id[3]["lost_events"] == 0
    assert by_id[7]["kind"] == "black"
    assert data["history"][-1]["event"] == "assigned"


def test_nodes_knows_configured_module(client):
    mgr, manager = canopen_with_module(configured=True)
    client.dependency_overrides[can_routes.get_manager] = lambda: manager
    node = {n["node_id"]: n for n in TestClient(client).get("/api/can/nodes").json()["nodes"]}[3]
    assert node["configured"] is True and node["device_id"] == "ein4_x"


def test_scan_runs_and_returns_nodes(client):
    mgr, manager = canopen_with_module()
    mgr.scan_bus = AsyncMock(return_value={"nodes": [], "history": []})
    client.dependency_overrides[can_routes.get_manager] = lambda: manager
    reply = TestClient(client).post("/api/can/scan")
    assert reply.status_code == 200
    assert {n["node_id"] for n in reply.json()["nodes"]} == {3, 7}


def test_scan_in_progress_is_409(client):
    mgr, manager = canopen_with_module()
    mgr.scan_bus = AsyncMock(side_effect=RuntimeError("scan in progress"))
    client.dependency_overrides[can_routes.get_manager] = lambda: manager
    assert TestClient(client).post("/api/can/scan").status_code == 409


def test_scan_on_slave_is_400(client):
    mgr, manager = canopen_with_module()
    mgr._mode = "slave"
    client.dependency_overrides[can_routes.get_manager] = lambda: manager
    assert TestClient(client).post("/api/can/scan").status_code == 400


def test_viewer_may_not_scan():
    assert not role_allows(Role.VIEWER, "POST", "/api/can/scan")
    assert not role_allows(Role.VIEWER, "GET", "/api/can/nodes")


# ------------------------------------------------------------ add-discovered


@pytest.fixture
def saved(monkeypatch):
    """Sections as the panel is shown them; what is added lands here."""
    sections: dict = {"remote_devices": [], "remote_inputs": []}

    async def current(section):
        return copy.deepcopy(sections.get(section) or [])

    def append(config_file, new):
        for section, entries in new.items():
            sections[section] = [*sections[section], *entries]

    async def stored_boneio():
        return BONEIO

    monkeypatch.setattr(proposal_routes, "_current", current)
    monkeypatch.setattr(remote_add, "_append_to_file", append)
    monkeypatch.setattr(config_core, "reload_after_save", AsyncMock(return_value=[]))
    monkeypatch.setattr(config_core, "_stored_boneio", stored_boneio)
    return sections


def app_state(manager):
    state = MagicMock()
    state.manager = manager
    return state


def add(body, monkeypatch, manager):
    monkeypatch.setattr(config_core, "_get_app_state", lambda: app_state(manager))
    request = MagicMock()
    request.state.api_key = None
    return asyncio.run(remote_add.add_discovered_device(remote_add.NewDevice(**body), request))


def test_add_found_module_creates_device_and_four_inputs(saved, monkeypatch):
    mgr, manager = canopen_with_module()
    result = add({"kind": "edge_input4", "serial": "a83c6b64"}, monkeypatch, manager)
    assert result["saved"] is True
    (device,) = saved["remote_devices"]
    assert device == {"id": "ein4_a83c6b64", "name": "CAN input controller a83c6b64", "protocol": "can",
                      "device_type": "edge_input4", "can": {"serial": "a83c6b64"}}
    assert [(i["id"], i["input_id"], i["mode"], i["show_in_ha"], i["remote_source"], i["device_id"])
            for i in saved["remote_inputs"]] == [
        (f"ein4_a83c6b64_{n}", str(n), "event", True, "can", "ein4_a83c6b64") for n in range(1, 5)
    ]
    yaml.safe_dump(saved)  # plain data, savable


def test_add_twice_is_409(saved, monkeypatch):
    mgr, manager = canopen_with_module()
    add({"kind": "edge_input4", "serial": "a83c6b64"}, monkeypatch, manager)
    with pytest.raises(HTTPException) as err:
        add({"kind": "edge_input4", "serial": "A83C6B64"}, monkeypatch, manager)
    assert err.value.status_code == 409


def test_add_unknown_serial_is_404(saved, monkeypatch):
    mgr, manager = canopen_with_module()
    with pytest.raises(HTTPException) as err:
        add({"kind": "edge_input4", "serial": "12345678"}, monkeypatch, manager)
    assert err.value.status_code == 404


# --------------------------------------------------------- a slave Black


def with_slave(description) -> tuple[CANopenManager, MagicMock]:
    mgr, manager = canopen_with_module()
    node = mgr.nodes[7]
    node.serial, node.description = "cc123456", description
    return mgr, manager


SLAVE = SlaveDescription(
    own_network=False,
    outputs=(DescribedOutput(0, "hall", "Światło hol", "light"),),
    inputs=(
        DescribedInput(5, "hall_button", "Przycisk hol", "event", None),
        DescribedInput(7, "door", "Drzwi", "binary_sensor", "door"),
    ),
)


def test_a_found_slave_black_is_added_with_its_inputs_as_it_names_them(saved, monkeypatch):
    mgr, manager = with_slave(SLAVE)
    add({"kind": "can_black", "serial": "cc123456"}, monkeypatch, manager)
    (device,) = saved["remote_devices"]
    assert device == {"id": "black_cc123456", "name": "boneIO Black cc123456", "protocol": "can",
                      "device_type": "boneio_black", "can": {"serial": "cc123456"}}
    assert saved["remote_inputs"] == [
        {"id": "black_cc123456_hall_button", "name": "Przycisk hol", "remote_source": "can",
         "device_id": "black_cc123456", "input_id": "5", "mode": "event", "show_in_ha": True,
         "enable_triple_click": True},
        {"id": "black_cc123456_door", "name": "Drzwi", "remote_source": "can", "device_id": "black_cc123456",
         "input_id": "7", "mode": "binary_sensor", "show_in_ha": True, "device_class": "door"},
    ]


def test_a_slave_with_its_own_network_keeps_its_inputs_out_of_ha_here(saved, monkeypatch):
    mgr, manager = with_slave(SlaveDescription(own_network=True, inputs=SLAVE.inputs))
    add({"kind": "can_black", "serial": "cc123456"}, monkeypatch, manager)
    assert [i["show_in_ha"] for i in saved["remote_inputs"]] == [False, False]


def test_a_slave_removed_and_added_again_gets_its_inputs_back_not_twice(saved, monkeypatch):
    mgr, manager = with_slave(SLAVE)
    kept = {"id": "black_cc123456_hall_button", "name": "Hol", "remote_source": "can",
            "device_id": "black_cc123456", "input_id": "5", "mode": "event",
            "actions": {"single": [{"action": "mqtt", "topic": "hall/click", "action_mqtt_msg": "x"}]}}
    saved["remote_inputs"] = [kept]  # left behind when the device was removed
    add({"kind": "can_black", "serial": "cc123456"}, monkeypatch, manager)
    assert [i["id"] for i in saved["remote_inputs"]] == ["black_cc123456_hall_button", "black_cc123456_door"]
    assert saved["remote_inputs"][0] == kept


def test_an_older_slave_black_is_added_without_inputs(saved, monkeypatch):
    mgr, manager = with_slave(None)
    add({"kind": "can_black", "serial": "cc123456"}, monkeypatch, manager)
    assert len(saved["remote_devices"]) == 1
    assert saved["remote_inputs"] == []


def test_a_module_serial_is_no_slave_black(saved, monkeypatch):
    mgr, manager = with_slave(SLAVE)
    with pytest.raises(HTTPException) as err:
        add({"kind": "can_black", "serial": "a83c6b64"}, monkeypatch, manager)
    assert err.value.status_code == 404


def test_nodes_tell_a_slave_black_and_what_it_has(client):
    mgr, manager = with_slave(SLAVE)
    client.dependency_overrides[can_routes.get_manager] = lambda: manager
    node = {n["node_id"]: n for n in TestClient(client).get("/api/can/nodes").json()["nodes"]}[7]
    assert node["configured"] is False
    assert node["io"] == {"inputs": 2, "outputs": 1, "covers": 0, "own_network": False}
