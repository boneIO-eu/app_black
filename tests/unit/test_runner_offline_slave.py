"""A CAN slave uses its mqtt section only when it has its own network.

Every factory configuration has one; a slave wired only to the CAN bus would
otherwise retry a broker it cannot reach and queue every message meanwhile.
"""

from boneio.runner import is_offline_can_slave

MQTT = {"host": "broker"}


def test_only_a_slave_without_own_network_is_offline():
    assert is_offline_can_slave({"mqtt": MQTT, "can": {"enabled": True, "mode": "slave"}})
    assert not is_offline_can_slave({"mqtt": MQTT, "can": {"enabled": True, "mode": "slave", "own_network": True}})
    assert not is_offline_can_slave({"mqtt": MQTT, "can": {"enabled": True, "mode": "master"}})
    assert not is_offline_can_slave({"mqtt": MQTT, "can": {"enabled": False, "mode": "slave"}})
    assert not is_offline_can_slave({"mqtt": MQTT})
