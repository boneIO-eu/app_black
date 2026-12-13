"""Entity descriptions are built for whoever reads them: the broker or the native API."""

from types import SimpleNamespace

from boneio.core.config.config_helper import ConfigHelper
from boneio.core.net import mdns
from boneio.runner import discovery_wanted, native_api_served


def test_discovery_is_built_for_mqtt_or_the_native_api():
    assert discovery_wanted(True, SimpleNamespace(native_api_enabled=False)) is True
    assert discovery_wanted(False, SimpleNamespace(native_api_enabled=True)) is True
    assert discovery_wanted(False, SimpleNamespace(native_api_enabled=False)) is False


def test_the_native_api_is_served_where_the_section_is_on_and_someone_can_connect():
    on = {"native_api": {"enabled": True}}
    assert native_api_served(on) is True
    assert native_api_served({**on, "can": {"enabled": True, "mode": "master"}}) is True
    assert native_api_served({**on, "can": {"enabled": True, "mode": "slave", "own_network": True}}) is True
    assert native_api_served({**on, "can": {"enabled": True, "mode": "slave"}}) is False
    assert native_api_served({}) is False
    assert native_api_served({"native_api": {"enabled": False}}) is False


def test_a_slave_without_its_own_network_does_not_announce_the_native_api():
    config = {"native_api": {"enabled": True}, "can": {"enabled": True, "mode": "slave"}}
    helper = ConfigHelper(
        name="x",
        version="1.1",
        web_port=8090,
        is_web_active=True,
        network_info={"ip": "192.168.1.10", "mac": "aa:bb:cc:8c:7d:f0"},
        native_api_enabled=native_api_served(config),
    )
    assert "api=1" not in mdns.publish_command(helper)
