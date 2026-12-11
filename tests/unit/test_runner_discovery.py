"""Entity descriptions are built for whoever reads them: the broker or the native API."""

from types import SimpleNamespace

from boneio.runner import discovery_wanted


def test_discovery_is_built_for_mqtt_or_the_native_api():
    assert discovery_wanted(True, SimpleNamespace(native_api_enabled=False)) is True
    assert discovery_wanted(False, SimpleNamespace(native_api_enabled=True)) is True
    assert discovery_wanted(False, SimpleNamespace(native_api_enabled=False)) is False
