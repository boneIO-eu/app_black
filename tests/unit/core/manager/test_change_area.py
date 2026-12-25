"""Moving one entity to another area: the same live object, no relay touched, no section reloaded.

Its discovery is taken down and announced again the way a reload of its
section does it, and what is announced is exactly what a full discovery
announces for it afterwards, payload for payload.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from boneio.components.input.remote.base import RemoteInputBase
from boneio.core.manager import inputs as inputs_module
from boneio.core.manager import outputs as outputs_module
from tests.mocks.area_controller import build, full_discovery, meta


def _topic(ha_type: str, object_id: str) -> str:
    return f"homeassistant/{ha_type}/blk0001/{object_id}/config"


#: source, id, its main topic, and the (source, id) of every payload a full
#: discovery announces for it.
ITEMS = {
    "output": ("output", "out1", _topic("light", "out1"),
               {("output", "out1"), ("virtual_energy_sensor", "ves1")}),
    "group": ("group", "grupa", _topic("switch", "grupa"), {("group", "grupa")}),
    "cover": ("cover", "roleta", _topic("cover", "roleta"), {("cover", "roleta"), ("sensor", "sun_on_roleta")}),
    "event": ("input", "btn", _topic("event", "btn"), {("input", "btn")}),
    "binary_sensor": ("input", "door", _topic("binary_sensor", "door"), {("input", "door")}),
}


@pytest.fixture(autouse=True)
def no_pause(monkeypatch):
    monkeypatch.setattr(outputs_module, "DISCOVERY_REMOVAL_PAUSE", 0)
    monkeypatch.setattr(inputs_module, "DISCOVERY_REMOVAL_PAUSE", 0)


@pytest.fixture
async def ctl():
    return await build()


def _live(ctl, source: str, item_id: str):
    mgr = ctl.mgr
    return {
        "output": mgr.outputs.get_output,
        "group": mgr.outputs.get_output_group,
        "cover": mgr.covers.get_cover,
        "input": mgr.inputs.get_input,
    }[source](item_id)


def _split(sent):
    """(topics removed, topic -> payload announced), and whether every removal came first."""
    removed = [topic for topic, payload in sent if payload is None]
    announced = {topic: payload for topic, payload in sent if payload is not None}
    first_announce = next((i for i, (_, payload) in enumerate(sent) if payload is not None), len(sent))
    in_order = all(payload is not None for _, payload in sent[first_announce:])
    return removed, announced, in_order


async def test_moving_an_output_keeps_its_object_and_never_drives_the_relay(ctl):
    before = ctl.mgr.outputs.get_output("out1")
    topics_before = set(ctl.mgr.outputs._ha_topics)

    moved = await ctl.mgr.change_area("output", "out1", "kuchnia", AsyncMock())

    assert moved is True
    assert ctl.mgr.outputs.get_output("out1") is before
    assert before.area == "kuchnia"
    assert ctl.mcp.set_pin_value.call_args_list == []
    assert ctl.mcp.configure_pin_as_output.call_args_list == []
    assert ctl.mgr.outputs._ha_topics == topics_before


@pytest.mark.parametrize("child_devices", [False, True])
@pytest.mark.parametrize("kind", list(ITEMS))
async def test_one_entity_moves_alone_announcing_exactly_its_topics(kind, child_devices):
    ctl = await build(child_devices=child_devices)
    source, item_id, main_topic, own = ITEMS[kind]
    live = _live(ctl, source, item_id)

    await ctl.mgr.change_area(source, item_id, "kuchnia", AsyncMock())

    removed, announced, in_order = _split(ctl.sent)
    assert _live(ctl, source, item_id) is live and live.area == "kuchnia"
    assert in_order
    oracle = {topic: payload for topic, payload in (await full_discovery(ctl)).items() if meta(payload) in own}
    assert announced == oracle
    if source == "input" and child_devices:
        # As a reload of the inputs does: in this mode it looks for the
        # area's shared device, finds nothing, and announces over the topic.
        assert removed == []
    else:
        assert removed == [main_topic]
    assert ctl.mcp.set_pin_value.call_args_list == []


async def test_the_same_area_writes_and_publishes_nothing(ctl):
    persist = AsyncMock()

    moved = await ctl.mgr.change_area("output", "out1", "salon", persist)

    assert moved is False
    persist.assert_not_awaited()
    assert ctl.sent == []


async def test_clearing_the_area_moves_it_to_none(ctl):
    await ctl.mgr.change_area("cover", "roleta", None, AsyncMock())

    assert ctl.mgr.covers.get_cover("roleta").area is None
    _, announced, _ = _split(ctl.sent)
    assert announced[_topic("cover", "roleta")]["device"]["identifiers"] == ["boneio/blk0001"]


async def test_no_section_is_reloaded(ctl, monkeypatch):
    reloads = {name: AsyncMock() for name in ("reload_config", "_reload_config_locked")}
    for name, mock in reloads.items():
        monkeypatch.setattr(ctl.mgr, name, mock)
    for owner, name in ((ctl.mgr.outputs, "reload_outputs"), (ctl.mgr.covers, "reload_covers"),
                        (ctl.mgr.inputs, "reload_inputs")):
        reloads[name] = MagicMock()
        monkeypatch.setattr(owner, name, reloads[name])

    for source, item_id, _, _ in ITEMS.values():
        await ctl.mgr.change_area(source, item_id, "kuchnia", AsyncMock())

    assert all(not mock.called for mock in reloads.values()), reloads


async def test_a_failed_write_changes_nothing_live(ctl):
    persist = AsyncMock(side_effect=OSError("disk full"))

    with pytest.raises(OSError):
        await ctl.mgr.change_area("output", "out1", "kuchnia", persist)

    assert ctl.mgr.outputs.get_output("out1").area == "salon"
    assert ctl.sent == []


async def test_a_move_that_fails_after_the_write_reloads_that_section(ctl, monkeypatch):
    reload = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr(ctl.mgr, "_reload_config_locked", reload)
    monkeypatch.setattr(ctl.mgr.covers, "move_to_area", AsyncMock(side_effect=RuntimeError("broken")))

    assert await ctl.mgr.change_area("cover", "roleta", "kuchnia", AsyncMock()) is True

    reload.assert_awaited_once_with(["cover"])


async def test_a_failed_move_and_reload_is_an_error(ctl, monkeypatch):
    monkeypatch.setattr(ctl.mgr, "_reload_config_locked", AsyncMock(return_value={"status": "error"}))
    monkeypatch.setattr(ctl.mgr.inputs, "move_to_area", AsyncMock(side_effect=RuntimeError("broken")))

    with pytest.raises(RuntimeError):
        await ctl.mgr.change_area("input", "btn", "kuchnia", AsyncMock())


async def test_a_move_the_reload_made_is_no_error_though_another_entry_failed(ctl, monkeypatch):
    async def partly(_sections):
        ctl.mgr.inputs.get_input("btn").area = "kuchnia"
        return {"status": "error", "failed_sections": [{"section": "input", "error": "event 'x': no pin"}]}

    monkeypatch.setattr(ctl.mgr, "_reload_config_locked", partly)
    monkeypatch.setattr(ctl.mgr.inputs, "move_to_area", AsyncMock(side_effect=RuntimeError("broken")))
    assert await ctl.mgr.change_area("input", "btn", "kuchnia", AsyncMock()) is True


async def test_a_failed_reload_of_the_files_is_an_error_though_the_move_began(ctl, monkeypatch):
    async def began(_id, area):
        ctl.mgr.inputs.get_input("btn").area = area
        raise RuntimeError("not announced")

    monkeypatch.setattr(ctl.mgr, "_reload_config_locked", AsyncMock(return_value={"status": "error", "failed_sections": []}))
    monkeypatch.setattr(ctl.mgr.inputs, "move_to_area", began)
    with pytest.raises(RuntimeError, match="not moved"):
        await ctl.mgr.change_area("input", "btn", "kuchnia", AsyncMock())


async def test_a_move_waits_for_a_reload_in_progress(ctl):
    persist = AsyncMock()
    async with ctl.mgr._reload_lock:
        moving = asyncio.create_task(ctl.mgr.change_area("group", "grupa", "kuchnia", persist))
        await asyncio.sleep(0.01)
        persist.assert_not_awaited()
    assert await moving is True
    persist.assert_awaited_once()


@pytest.mark.parametrize(("source", "item_id"), [("output", "nope"), ("cover", "nope"), ("input", "remote"),
                                                 ("template", "out1")])
async def test_what_cannot_be_moved_is_refused_before_anything_is_written(ctl, source, item_id):
    ctl.mgr.inputs._inputs["remote"] = MagicMock(spec=RemoteInputBase, area="salon")
    persist = AsyncMock()

    with pytest.raises(LookupError):
        await ctl.mgr.change_area(source, item_id, "kuchnia", persist)

    persist.assert_not_awaited()
    assert ctl.sent == []
