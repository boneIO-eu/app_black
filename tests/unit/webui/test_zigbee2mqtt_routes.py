"""The panel API on a Zigbee2MQTT bridge.

A real bridge device on a fake broker, the routers behind the real auth
middleware: what ``/all`` shows of the bridge, which entries point at which
entity, what ``zigbee/set`` lets through and to whom, bridges seen on the
broker as proposals, and Zigbee sensors and thresholds in the sensor list.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from boneio.core.auth.api_keys import ApiKeyStore, KeyScope
from boneio.core.auth.models import Role
from boneio.core.auth.store import USERS_FILENAME, UserStore
from boneio.core.manager.remote import RemoteDeviceManager
from boneio.core.remote.zigbee2mqtt import Zigbee2MQTTDevice
from boneio.webui.middleware.auth import (
    AuthMiddleware,
    issue_token,
    set_allow_anonymous,
    set_auth_config,
    set_jwt_secret,
    set_key_store,
    set_user_store,
)
from boneio.webui.routes import remote_devices, sensors

SECRET = "test-secret-for-zigbee2mqtt-route-tests-32b"
FIXTURE = Path(__file__).parents[1] / "core" / "remote" / "fixtures" / "z2m_bridge_devices.json"
PLUG = "0x00158d0001a2b3c4"
BULB = "0x00158d0001a2b3c6"
DOOR = "0x00158d0001a2b3c7"
REMOTE = "0x00158d0001a2b3c9"
CLIMATE = "0x00158d0001a2b3ca"
BLIND = "0x00158d0001a2b3cb"
TRV = "0x00158d0001a2b3cc"

CONFIG = {
    "remote_outputs": [
        {"id": "gniazdko", "remote_source": "zigbee2mqtt", "device_id": "zigbee",
         "output_id": f"{PLUG}/state", "output_type": "switch"},
        # No id: the manager names it <device>_<output>.
        {"remote_source": "zigbee2mqtt", "device_id": "zigbee", "output_id": f"{BLIND}/state",
         "output_type": "cover"},
        # Another bridge's entry on the same address is not this bridge's.
        {"id": "obce", "remote_source": "zigbee2mqtt", "device_id": "other", "output_id": f"{BULB}/state"},
    ],
    "remote_inputs": [
        {"id": "kontaktron", "remote_source": "zigbee2mqtt", "device_id": "zigbee", "input_id": f"{DOOR}/contact"},
        {"id": "pilot_toggle", "remote_source": "zigbee2mqtt", "device_id": "zigbee",
         "input_id": f"{REMOTE}/action/toggle", "mode": "event"},
        {"id": "drzwi_mqtt", "remote_source": "mqtt", "device_id": "x", "input_id": "door",
         "topic": "zigbee2mqtt/door"},
        {"id": "inne_mqtt", "remote_source": "mqtt", "device_id": "x", "input_id": "y", "topic": "zigbee2mqtt2/door"},
    ],
}


class FakeBus:
    def __init__(self):
        self.listeners = {}
        self.sent = []

    async def subscribe_and_listen(self, topic, callback, *, retain_aware=False):
        self.listeners[topic] = callback

    async def unsubscribe_and_stop_listen(self, topic):
        self.listeners.pop(topic, None)

    def send_message(self, topic, payload, retain=False, qos=0):
        if not topic.endswith("/get"):
            self.sent.append((topic, json.loads(payload)))


@pytest.fixture
async def bridge():
    bus = FakeBus()
    device = Zigbee2MQTTDevice(id="zigbee", name="Zigbee")
    remote = RemoteDeviceManager(message_bus=bus)
    remote.add_device(device)
    await device.start(bus)
    feed = bus.listeners["zigbee2mqtt/#"]
    await feed("zigbee2mqtt/bridge/state", json.dumps({"state": "online"}), retained=True)
    await feed("zigbee2mqtt/bridge/devices", FIXTURE.read_text(), retained=True)
    await feed("zigbee2mqtt/climate_sensor", json.dumps({"temperature": 21.5}))
    yield SimpleNamespace(bus=bus, device=device, remote=remote, feed=feed)
    await device.stop()


@pytest.fixture
def api(tmp_path, bridge):
    users = UserStore(tmp_path / USERS_FILENAME)
    users.load()
    users.add_user("pawel", "dobre-haslo", Role.ADMIN)
    users.add_user("gosc", "dobre-haslo", Role.VIEWER)
    keys = ApiKeyStore.beside(users)
    set_jwt_secret(SECRET)
    set_auth_config({})
    set_allow_anonymous(False)
    set_user_store(users)
    set_key_store(keys)

    manager = SimpleNamespace(
        remote_devices=bridge.remote,
        config_helper=SimpleNamespace(get_config=lambda *a, **k: CONFIG),
    )
    app = FastAPI()
    app.include_router(remote_devices.router)
    app.include_router(sensors.router)
    app.add_middleware(AuthMiddleware)
    app.dependency_overrides[remote_devices.get_manager] = lambda: manager
    app.dependency_overrides[sensors.get_manager] = lambda: manager
    client = TestClient(app)
    client.manager, client.bridge, client.keys = manager, bridge, keys
    client.admin = {"Authorization": f"Bearer {issue_token(users.get_user('pawel'))}"}
    client.viewer = {"Authorization": f"Bearer {issue_token(users.get_user('gosc'))}"}
    yield client
    set_user_store(None)
    set_key_store(None)


def _bridge(api):
    devices = api.get("/api/remote-devices/all", headers=api.admin).json()["devices"]
    return next(d for d in devices if d["protocol"] == "zigbee2mqtt")


def _entity(element, ieee, prop):
    device = next(d for d in element["devices"] if d["ieee"] == ieee)
    return next(e for e in device["entities"] if e["property"] == prop)


# ------------------------------------------------------------------- /all


def test_all_shows_the_bridge_its_devices_and_their_entities(api):
    element = _bridge(api)
    assert (element["id"], element["name"], element["bridge_online"]) == ("zigbee", "Zigbee", True)
    plug = next(d for d in element["devices"] if d["ieee"] == PLUG)
    assert {"ieee", "friendly_name", "model", "vendor", "available", "entities"} <= plug.keys()
    assert plug["available"] is True
    state = _entity(element, PLUG, "state")
    assert {"key", "kind", "property", "label", "unit", "controllable", "diagnostic", "value", "values",
            "value_min", "value_max", "value_step", "features", "entry"} <= state.keys()
    assert (state["key"], state["kind"], state["controllable"]) == (f"{PLUG}/state", "switch", True)
    assert _entity(element, CLIMATE, "temperature")["value"] == 21.5


def test_each_entity_names_the_entry_that_points_at_it(api):
    element = _bridge(api)
    assert _entity(element, PLUG, "state")["entry"] == "gniazdko"
    assert _entity(element, DOOR, "contact")["entry"] == "kontaktron"
    # An entry without an id is shown under the id the manager gives it.
    assert _entity(element, BLIND, "state")["entry"] == f"zigbee_{BLIND}/state"
    assert _entity(element, BULB, "state")["entry"] is None
    assert _entity(element, PLUG, "power")["entry"] is None


def test_an_action_entity_names_an_entry_per_action_value(api):
    action = _entity(_bridge(api), REMOTE, "action")
    assert action["entry"] is None
    assert action["entries"] == {"toggle": "pilot_toggle"}


def test_mqtt_inputs_under_the_bridge_topic_are_named(api):
    assert _bridge(api)["overlapping_mqtt_inputs"] == ["drzwi_mqtt"]


def test_a_numeric_entity_carries_the_sensor_id_a_thermostat_or_threshold_uses(api):
    temperature = _entity(_bridge(api), CLIMATE, "temperature")
    assert temperature["sensor_id"] == f"zigbee_{CLIMATE}_temperature"


# ------------------------------------------------------------- zigbee/set


def _set(api, ieee, payload, headers=None, device="zigbee"):
    return api.post(f"/api/remote-devices/{device}/zigbee/set", json={"ieee": ieee, "payload": payload},
                    headers=headers if headers is not None else api.admin)


def test_a_viewer_sets_a_thermostat_head_like_any_other_control(api):
    reply = _set(api, TRV, {"current_heating_setpoint": 21, "system_mode": "heat"}, api.viewer)
    assert reply.status_code == 200, reply.text
    assert reply.json() == {"ok": True}
    assert api.bridge.bus.sent[-1] == ("zigbee2mqtt/trv/set", {"current_heating_setpoint": 21, "system_mode": "heat"})


def test_brightness_and_position_are_settable_through_their_entity(api):
    assert _set(api, BULB, {"state": "ON", "brightness": 120}).json() == {"ok": True}
    assert _set(api, BLIND, {"position": 40}).json() == {"ok": True}
    assert api.bridge.bus.sent[-1] == ("zigbee2mqtt/blind/set", {"position": 40})


@pytest.mark.parametrize(
    "payload",
    [{"power": 10}, {"state": "ON", "nonsense": 1}, {}, {"temperature": 3}],
)
def test_a_property_that_cannot_be_set_is_refused(api, payload):
    ieee = CLIMATE if "temperature" in payload else PLUG
    reply = _set(api, ieee, payload)
    assert reply.status_code == 422
    assert not api.bridge.bus.sent


@pytest.mark.parametrize(
    ("device", "ieee"),
    [("nowhere", PLUG), ("zigbee", "0xdeadbeef00000000")],
)
def test_an_unknown_bridge_or_device_is_not_found(api, device, ieee):
    assert _set(api, ieee, {"state": "ON"}, device=device).status_code == 404


def test_a_device_that_is_not_a_bridge_is_not_found(api):
    from boneio.core.remote.mqtt import MQTTRemoteDevice

    api.bridge.remote.add_device(MQTTRemoteDevice(id="shed", name="Shed"))
    assert _set(api, PLUG, {"state": "ON"}, device="shed").status_code == 404


async def test_a_device_out_of_reach_is_reported_not_crashed_on(api):
    await api.bridge.feed("zigbee2mqtt/bridge/state", json.dumps({"state": "offline"}))
    reply = _set(api, PLUG, {"state": "ON"})
    assert reply.status_code == 200
    assert reply.json() == {"ok": False}


@pytest.mark.parametrize("scope", [KeyScope.READ, KeyScope.PROPOSE, KeyScope.WRITE])
def test_an_api_key_does_not_switch_a_zigbee_device(api, scope):
    secret = api.keys.create(f"agent-{scope}", "pawel", scope, 30)[1]
    reply = _set(api, PLUG, {"state": "ON"}, {"Authorization": f"Bearer {secret}"})
    assert reply.status_code == 403
    assert not api.bridge.bus.sent


# ---------------------------------------------------------- autodiscovery


async def test_bridges_seen_on_the_broker_are_proposed_once_and_not_when_configured(api):
    remote = api.bridge.remote
    await remote.initialize(delay_seconds=0)
    listen = api.bridge.bus.listeners["+/bridge/state"]
    await listen("zigbee2mqtt/bridge/state", json.dumps({"state": "online"}))  # configured
    await listen("garage/bridge/state", json.dumps({"state": "online"}))
    await listen("attic/bridge/state", "offline")
    await listen("boneio/bridge/state", "online")  # a topic a bridge may not use
    reply = api.get("/api/remote-devices/autodiscovered", headers=api.admin).json()
    assert reply["zigbee2mqtt"] == [{"kind": "zigbee2mqtt", "base_topic": "garage", "online": True}]
    await listen("garage/bridge/state", json.dumps({"state": "offline"}))
    assert api.get("/api/remote-devices/autodiscovered", headers=api.admin).json()["zigbee2mqtt"] == []


async def test_the_bridge_listener_is_subscribed_once(api):
    remote = api.bridge.remote
    calls = []
    original = api.bridge.bus.subscribe_and_listen

    async def counting(topic, callback, *, retain_aware=False):
        calls.append(topic)
        await original(topic, callback, retain_aware=retain_aware)

    api.bridge.bus.subscribe_and_listen = counting
    await remote.initialize(delay_seconds=0)
    await remote.reload([])
    assert calls.count("+/bridge/state") == 1


# ---------------------------------------------------------------- sensors


def test_the_sensor_list_has_zigbee_sensors_and_thresholds(api):
    from boneio.components.input.threshold import ThresholdInput

    threshold = object.__new__(ThresholdInput)
    threshold.__dict__.update(_id="za_cieplo", _name="Za ciepło", sensor_id=f"zigbee_{CLIMATE}_temperature",
                              _state=True, _pin=f"threshold:zigbee_{CLIMATE}_temperature")
    api.manager.inputs = SimpleNamespace(get_inputs_list=lambda: [threshold])
    api.manager.sensors = SimpleNamespace(**{name: (lambda: []) for name in (
        "get_dallas_sensors", "get_all_temp_sensors", "get_adc_sensors", "get_system_sensors",
        "get_sun_sensors", "get_ina219_sensors", "get_ina226_sensors")})
    api.manager.modbus = SimpleNamespace(get_all_coordinators=lambda: {})
    reply = api.get("/api/sensors/loaded", headers=api.admin).json()
    temperature = next(s for s in reply["zigbee2mqtt"] if s["id"] == f"zigbee_{CLIMATE}_temperature")
    assert temperature == {"id": f"zigbee_{CLIMATE}_temperature", "name": "climate_sensor temperature",
                           "unit": "°C", "state": 21.5, "device_id": "zigbee", "diagnostic": False}
    assert not any(s["id"].endswith("_state") for s in reply["zigbee2mqtt"])  # numeric only
    assert reply["threshold"] == [{"id": "za_cieplo", "name": "Za ciepło",
                                   "sensor_id": f"zigbee_{CLIMATE}_temperature", "state": True}]


# ------------------------------------------------- zigbee/set: who and what


@pytest.mark.parametrize(
    ("ieee", "payload"),
    [(PLUG, {"state": "ON"}), (PLUG, {"state": "TOGGLE"}), (BULB, {"brightness": 120, "color": {"x": 0.3, "y": 0.3}}),
     (BLIND, {"state": "STOP"}), (BLIND, {"position": 40}),
     (TRV, {"system_mode": "off"}), (TRV, {"current_heating_setpoint": 19.5})],
)
def test_a_viewer_operates_a_device(api, ieee, payload):
    reply = _set(api, ieee, payload, api.viewer)
    assert reply.status_code == 200, reply.text
    assert reply.json() == {"ok": True}


@pytest.mark.parametrize(("ieee", "payload"), [(PLUG, {"child_lock": "LOCK"}), (TRV, {"child_lock": "UNLOCK"}),
                                               (PLUG, {"state": "ON", "child_lock": "LOCK"})])
def test_a_viewer_does_not_change_a_devices_settings(api, ieee, payload):
    assert _set(api, ieee, payload, api.viewer).status_code == 403
    assert not api.bridge.bus.sent


def test_an_administrator_changes_a_devices_settings(api):
    assert _set(api, PLUG, {"child_lock": "LOCK"}).json() == {"ok": True}
    assert api.bridge.bus.sent[-1] == ("zigbee2mqtt/plug/set", {"child_lock": "LOCK"})


@pytest.mark.parametrize(
    ("ieee", "payload"),
    [(PLUG, {"state": "MAYBE"}), (PLUG, {"state": True}), (PLUG, {"child_lock": "ON"}),
     (TRV, {"system_mode": "turbo"}), (TRV, {"current_heating_setpoint": 31}),
     (TRV, {"current_heating_setpoint": 4.5}), (TRV, {"current_heating_setpoint": "21"}),
     (TRV, {"current_heating_setpoint": True}), (BLIND, {"state": "UP"}), (BLIND, {"position": "half"}),
     (BULB, {"brightness": {"value": 3}}), (BULB, {"state": ["ON"]})],
)
def test_a_value_the_property_does_not_take_is_refused(api, ieee, payload):
    reply = _set(api, ieee, payload)
    assert reply.status_code == 422, reply.text
    assert not api.bridge.bus.sent


# ------------------------------------------------ zigbee/set: interlock


def _interlocked(api, other_state="ON", entity=f"{PLUG}/state", output_type="switch"):
    from unittest.mock import MagicMock

    from boneio.components.output.remote import RemoteOutputBase
    from boneio.integration.interlock import SoftwareInterlockManager

    interlock = SoftwareInterlockManager()
    entry = RemoteOutputBase(id="gniazdko", name="Gniazdko", device_id="zigbee", output_id=entity,
                             remote_source="zigbee2mqtt", event_bus=MagicMock(), output_type=output_type,
                             interlock_manager=interlock, interlock_groups=["pompa"])
    other = type("Other", (), {"id": "druga", "state": other_state})()
    interlock.register(entry, ["pompa"])
    interlock.register(other, ["pompa"])
    api.manager.outputs = SimpleNamespace(get_all_outputs=lambda: {"gniazdko": entry})
    return entry


@pytest.mark.parametrize("payload", [{"state": "ON"}, {"state": "TOGGLE"}])
def test_zigbee_set_refuses_turning_on_an_entry_its_interlock_blocks(api, payload):
    _interlocked(api)
    reply = _set(api, PLUG, payload, api.viewer)
    assert reply.status_code == 409, reply.text
    assert "Gniazdko" in reply.json()["detail"]
    assert not api.bridge.bus.sent


def test_zigbee_set_refuses_brightness_on_an_interlocked_light(api):
    _interlocked(api, entity=f"{BULB}/state", output_type="light")
    assert _set(api, BULB, {"brightness": 120}).status_code == 409
    assert _set(api, BULB, {"brightness": 0}).json() == {"ok": True}


def test_zigbee_set_turns_off_or_turns_on_when_the_group_is_free(api):
    _interlocked(api)
    assert _set(api, PLUG, {"state": "OFF"}).json() == {"ok": True}
    _interlocked(api, other_state="OFF")
    assert _set(api, PLUG, {"state": "ON"}).json() == {"ok": True}


def test_output_action_route_refuses_turning_on_an_interlocked_entry(api):
    _interlocked(api, entity="relay")  # the route's path takes an output id without a slash
    reply = api.post("/api/remote-devices/zigbee/output/relay/action", json={"action": "ON"}, headers=api.admin)
    assert reply.status_code == 409, reply.text
    assert not api.bridge.bus.sent


# ------------------------------------------- zigbee/set: settable and roles

LOCK = "0x00158d0001a2b3cd"


def test_an_entity_says_whether_it_can_be_set(api):
    element = _bridge(api)
    assert _entity(element, TRV, "current_heating_setpoint")["settable"] is True
    assert _entity(element, PLUG, "child_lock")["settable"] is True
    assert _entity(element, PLUG, "power")["settable"] is False


def test_a_lock_typed_setting_such_as_a_heads_child_lock_is_for_an_administrator(api):
    """Zigbee2MQTT exposes a head's child lock as a lock on property child_lock:
    a setting of the device, not a door. Only a door lock (property state) is read-only."""
    assert _entity(_bridge(api), TRV, "child_lock")["settable"] is True
    assert _entity(_bridge(api), LOCK, "state")["settable"] is False
    assert _set(api, TRV, {"child_lock": "LOCK"}).json() == {"ok": True}
    assert api.bridge.bus.sent[-1] == ("zigbee2mqtt/trv/set", {"child_lock": "LOCK"})


def test_a_lock_is_not_set_through_zigbee_set(api):
    reply = _set(api, LOCK, {"state": "UNLOCK"})
    assert reply.status_code == 422, reply.text
    assert not api.bridge.bus.sent


async def test_a_lights_own_settings_are_for_an_administrator(api):
    devices = json.loads(FIXTURE.read_text())
    bulb = next(d for d in devices if d["ieee_address"] == BULB)
    bulb["definition"]["exposes"][0]["features"].append(
        {"type": "numeric", "name": "color_temp_startup", "property": "color_temp_startup", "access": 7})
    await api.bridge.feed("zigbee2mqtt/bridge/devices", json.dumps(devices), retained=True)
    assert _set(api, BULB, {"color_temp_startup": 300}, api.viewer).status_code == 403
    assert _set(api, BULB, {"color_temp": 300}, api.viewer).json() == {"ok": True}
    assert _set(api, BULB, {"color_temp_startup": 300}).json() == {"ok": True}
