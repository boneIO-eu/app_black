"""Cover groups in CoverManager: registry, reload, HA discovery, native API."""

from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

sys.modules.setdefault("gpiod", MagicMock())
sys.modules.setdefault("gpiod.line", sys.modules["gpiod"].line)

from boneio.const import CLOSED, IDLE, OPEN
from boneio.core.config.config_helper import ConfigHelper
from boneio.core.events import EventBus
from boneio.core.manager.covers import CoverManager
from boneio.core.native_api.entities import describe
from boneio.core.utils import TimePeriod

DISCOVERY_TOPIC = "homeassistant/cover/serial/g/config"


def member(position=0, kind="time", available=True):
    return SimpleNamespace(
        position=position,
        tilt_position=position,
        kind=kind,
        current_operation=IDLE,
        is_open=position > 0,
        available=available,
        show_in_ha=False,
    )


def make_manager(groups, covers=()):
    manager = MagicMock()
    manager.outputs.get_all_outputs.return_value = {}
    manager._topic_prefix = "boneio"
    manager._message_bus = MagicMock()
    manager._event_bus = EventBus(loop=MagicMock())
    manager._config_helper = MagicMock()
    manager._config_helper.topic_prefix = "boneio"
    manager._config_helper.get_autodiscovery_topics_for_id.return_value = []
    manager._config_helper.get_config.return_value = {"cover_group": groups}
    manager.run_cover_command = AsyncMock()
    covers_mgr = CoverManager(manager=manager, cover_config=[])
    covers_mgr._covers.update(covers)
    return manager, covers_mgr


def group_cfg(id="g", covers=("a", "b"), **kw):
    return {"id": id, "covers": list(covers), **kw}


def listeners(manager, entity_id):
    return set(manager._event_bus._event_listeners["cover"].get(entity_id, {}))


def test_groups_not_in_get_all_covers():
    manager, mgr = make_manager([group_cfg()], {"a": member(), "b": member()})
    mgr._configure_cover_groups()
    assert mgr.get_cover_group("g") is not None
    assert "g" not in mgr.get_all_covers() and "g" not in mgr._covers
    assert mgr.get_cover("g") is None
    assert list(mgr.get_all_cover_groups()) == ["g"]


def test_get_controllable_returns_cover_or_group():
    a = member()
    manager, mgr = make_manager([group_cfg()], {"a": a, "b": member()})
    mgr._configure_cover_groups()
    assert mgr.get_controllable("a") is a
    assert mgr.get_controllable("g") is mgr.get_cover_group("g")
    assert mgr.get_controllable("nope") is None


def test_group_registered_under_stripped_id_and_publishes_initial_state():
    manager, mgr = make_manager([group_cfg(id="Żaluzje")], {"a": member(100), "b": member(100)})
    mgr._configure_cover_groups()
    group = mgr.get_cover_group("Zaluzje")
    assert group is not None and group.id == "Zaluzje"
    topics = {c.kwargs["topic"]: c.kwargs["payload"] for c in manager._message_bus.send_message.call_args_list}
    assert topics["boneio/cover/Zaluzje/state"] == OPEN


def test_reload_removes_group_and_its_discovery():
    manager, mgr = make_manager([group_cfg()], {"a": member(), "b": member()})
    mgr._configure_cover_groups()
    assert listeners(manager, "a") == {"g"}
    manager._config_helper.get_autodiscovery_topics_for_id.return_value = [("cover", DISCOVERY_TOPIC)]
    manager._config_helper.get_config.return_value = {"cover_group": []}
    mgr.reload_cover_groups()
    assert mgr.get_cover_group("g") is None
    assert listeners(manager, "a") == set() and listeners(manager, "b") == set()
    manager.send_message.assert_any_call(topic=DISCOVERY_TOPIC, payload=None, retain=True)
    manager._config_helper.remove_autodiscovery_msg.assert_called_with("cover", DISCOVERY_TOPIC)


def test_reload_of_changed_group_leaves_no_stale_listeners():
    manager, mgr = make_manager([group_cfg()], {"a": member(), "b": member(), "c": member()})
    mgr._configure_cover_groups()
    old = mgr.get_cover_group("g")
    manager._config_helper.get_config.return_value = {"cover_group": [group_cfg(covers=("a", "c"))]}
    mgr.reload_cover_groups()
    assert mgr.get_cover_group("g") is not old
    assert mgr.get_cover_group("g").members == ["a", "c"]
    assert listeners(manager, "a") == {"g"} and listeners(manager, "c") == {"g"}
    assert listeners(manager, "b") == set()


def test_dropping_a_group_keeps_the_listeners_of_an_output_group_with_the_same_id():
    manager, mgr = make_manager([group_cfg()], {"a": member(), "b": member()})
    foreign = manager._event_bus.add_event_listener(
        event_type="output", entity_id="OUT_1", listener_id="g", target=AsyncMock()
    )
    mgr._configure_cover_groups()
    manager._config_helper.get_config.return_value = {"cover_group": []}
    mgr.reload_cover_groups()
    assert listeners(manager, "a") == set()
    assert manager._event_bus._event_listeners["output"]["OUT_1"]["g"] is foreign


def test_reload_of_unchanged_group_keeps_it():
    manager, mgr = make_manager([group_cfg()], {"a": member(), "b": member()})
    mgr._configure_cover_groups()
    old = mgr.get_cover_group("g")
    mgr.reload_cover_groups()
    assert mgr.get_cover_group("g") is old


def test_group_id_equal_to_cover_id_is_refused():
    manager, mgr = make_manager([group_cfg(id="a")], {"a": member(), "b": member()})
    mgr._configure_cover_groups()
    assert mgr.get_all_cover_groups() == {}
    assert listeners(manager, "a") == set()


def test_unavailable_group_publishes_nothing_until_a_member_returns():
    a, b = member(100, available=False), member(100, available=False)
    manager, mgr = make_manager([group_cfg()], {"a": a, "b": b})
    mgr._configure_cover_groups()
    group = mgr.get_cover_group("g")
    assert group.available is False
    topics = {c.kwargs["topic"]: c.kwargs["payload"] for c in manager._message_bus.send_message.call_args_list}
    assert topics == {"boneio/cover/g/availability": "offline"}
    a.available = True
    group.recompute()
    topics = {c.kwargs["topic"]: c.kwargs["payload"] for c in manager._message_bus.send_message.call_args_list}
    assert topics["boneio/cover/g/state"] == OPEN
    assert topics["boneio/cover/g/availability"] == "online"


def test_group_whose_members_all_drop_goes_offline_and_keeps_its_last_state():
    a, b = member(40), member(60)
    manager, mgr = make_manager([group_cfg()], {"a": a, "b": b})
    mgr._configure_cover_groups()
    group = mgr.get_cover_group("g")
    manager._message_bus.send_message.reset_mock()
    events = []
    manager._event_bus.trigger_event = events.append
    a.available = b.available = False
    group.recompute()
    sent = [(c.kwargs["topic"], c.kwargs["payload"], c.kwargs["retain"])
            for c in manager._message_bus.send_message.call_args_list]
    assert sent == [("boneio/cover/g/availability", "offline", True)]
    # The panel still gets the group, greyed out where its members were last seen.
    (event,) = events
    assert event.state.available is False and event.state.position == 50
    assert event.state.current_operation == "idle"


def test_group_discovery_needs_the_controller_and_the_group_available():
    manager, mgr = make_manager([group_cfg()], {"a": member(), "b": member()})
    mgr._configure_cover_groups()
    payload = manager.publish_ha_discovery.call_args.kwargs["payload"]
    assert {"topic": "boneio/cover/g/availability"} in payload["availability"]
    assert len(payload["availability"]) == 2 and payload["availability_mode"] == "all"


def test_refresh_counts_members_registered_after_the_group():
    manager, mgr = make_manager([group_cfg()])
    mgr._configure_cover_groups()
    mgr._covers.update({"a": member(100), "b": member(100)})
    mgr.refresh_cover_groups()
    states = [c.kwargs["payload"] for c in manager._message_bus.send_message.call_args_list
              if c.kwargs["topic"] == "boneio/cover/g/state"]
    assert states == [OPEN]


def test_cover_reload_keeps_group_listening():
    relay = lambda i: SimpleNamespace(id=i, turn_on=MagicMock(), turn_off=MagicMock(), async_send_state=MagicMock())
    relays = {f"OUT_0{i}": relay(f"OUT_0{i}") for i in range(1, 5)}
    cover = lambda cid, o, c: {
        "id": cid, "platform": "time_based", "open_relay": o, "close_relay": c,
        "open_time": TimePeriod(seconds=10), "close_time": TimePeriod(seconds=10),
        "restore_state": False, "show_in_ha": False,
    }
    covers_cfg = [cover("a", "OUT_01", "OUT_02"), cover("b", "OUT_03", "OUT_04")]
    manager = MagicMock()
    manager.outputs.get_output = relays.get
    manager.outputs.get_all_outputs.return_value = relays
    manager._topic_prefix = "boneio"
    manager._message_bus = MagicMock()
    manager._event_bus = EventBus(loop=MagicMock())
    manager._state_manager.get.return_value = {"position": 100}
    manager._config_helper = MagicMock()
    manager._config_helper.topic_prefix = "boneio"
    manager._config_helper.get_autodiscovery_topics_for_id.return_value = []
    manager._config_helper.get_config.return_value = {"cover": covers_cfg, "cover_group": [group_cfg()]}
    manager.loop = asyncio.new_event_loop()
    asyncio.set_event_loop(manager.loop)
    mgr = CoverManager(manager=manager, cover_config=covers_cfg)
    mgr._configure_cover_groups()
    group = mgr.get_cover_group("g")
    mgr.reload_covers()
    assert mgr.get_cover_group("g") is group
    assert listeners(manager, "a") == {"g"}
    assert manager._event_bus._event_listeners["cover"]["a"]["g"].target.__self__ is group


def announce(manager, mgr):
    asyncio.new_event_loop().run_until_complete(mgr.send_ha_autodiscovery())
    return {c.kwargs["id"]: c.kwargs["payload"] for c in manager.publish_ha_discovery.call_args_list}


def test_discovery_has_group_members_and_tilt_variant():
    manager, mgr = make_manager(
        [group_cfg(), group_cfg(id="plain", covers=("c", "d"))],
        {"a": member(kind="venetian"), "b": member(kind="venetian"), "c": member(), "d": member()},
    )
    mgr._configure_cover_groups()
    manager.publish_ha_discovery.reset_mock()
    published = announce(manager, mgr)
    assert published["g"]["tilt_command_topic"] == "boneio/cmd/cover/g/tilt"
    assert published["g"]["group"] == ["boneio_covera", "boneio_coverb"]
    assert "tilt_command_topic" not in published["plain"]
    assert published["plain"]["group"] == ["boneio_coverc", "boneio_coverd"]


def test_hidden_group_is_not_announced():
    manager, mgr = make_manager([group_cfg(show_in_ha=False)], {"a": member(), "b": member()})
    mgr._configure_cover_groups()
    manager.publish_ha_discovery.reset_mock()
    assert announce(manager, mgr) == {}


def test_tilt_change_announces_the_group_again():
    a = member(kind="venetian")
    manager, mgr = make_manager([group_cfg()], {"a": a, "b": member(kind="venetian")})
    mgr._configure_cover_groups()
    manager.publish_ha_discovery.reset_mock()
    mgr._covers["b"] = member(kind="time")
    mgr.refresh_cover_groups()
    payload = manager.publish_ha_discovery.call_args.kwargs["payload"]
    assert "tilt_command_topic" not in payload


def test_native_api_cover_members():
    helper = ConfigHelper(name="black", serial_override="blk0001")
    from boneio.integration.homeassistant import ha_cover_availabilty_message

    payload = ha_cover_availabilty_message(
        id="g", name="G", device_class=None, config_helper=helper, member_unique_ids=["x_covera", "x_coverb"]
    )
    assert payload["group"] == ["x_covera", "x_coverb"]
    entity = describe("cover", payload, helper)
    assert entity.public["members"] == ["x_covera", "x_coverb"]


def test_reload_sends_state_of_a_kept_group_again():
    manager, mgr = make_manager([group_cfg()], {"a": member(100), "b": member(100)})
    mgr._configure_cover_groups()
    old = mgr.get_cover_group("g")
    events = []
    manager._event_bus.trigger_event = events.append
    mgr.reload_cover_groups()
    assert mgr.get_cover_group("g") is old
    assert [e.entity_id for e in events] == ["g"]


def test_dropping_a_group_shadowed_by_a_cover_keeps_the_cover_discovery():
    manager, mgr = make_manager([group_cfg()], {"a": member(), "b": member()})
    mgr._configure_cover_groups()
    manager._config_helper.get_autodiscovery_topics_for_id.return_value = [("cover", DISCOVERY_TOPIC)]
    mgr._covers["g"] = member()
    with pytest.raises(RuntimeError, match="a cover has this id"):
        mgr.reload_cover_groups()
    assert mgr.get_cover_group("g") is None
    manager.send_message.assert_not_called()
    manager._config_helper.remove_autodiscovery_msg.assert_not_called()


def test_group_warns_once_about_members_that_are_nowhere(caplog):
    manager, mgr = make_manager([group_cfg(covers=("a", "ghost", "r"))], {"a": member()})
    manager._config_helper.get_config.return_value = {
        "cover_group": [group_cfg(covers=("a", "ghost", "r"))],
        "remote_outputs": [{"output_type": "cover", "device_id": "dev", "output_id": "r", "id": "r"}],
    }
    with caplog.at_level("WARNING"):
        mgr._configure_cover_groups()
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1 and warnings[0].endswith(": ghost")
    assert mgr.get_cover_group("g") is not None
