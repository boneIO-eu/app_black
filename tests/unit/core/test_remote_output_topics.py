"""An output of a device with MQTT topics of its own, such as an alarm panel's.

The controller is the real MQTT client on the in-memory broker of
test_remote_cover_mqtt.py; the panel is a listener there that does what a
Ropam NeoGSM-IP-64 does.
"""

from __future__ import annotations

import asyncio

import pytest
from pydantic import ValidationError

from boneio.components.output import mqtt_topics
from boneio.components.output.remote import RemoteOutputBase
from boneio.const import OFF, ON
from boneio.core.config.models.remote_outputs import RemoteOutput
from tests.unit.core import test_remote_cover_mqtt as covers
from tests.unit.core.test_remote_cover_mqtt import config, controller, device, start

broker, here = covers.broker, covers.here

OUT1, CMD1, STAT = "n64/c4/out1", "n64/c4/cmd/out/1", "n64/c4/stat"
ENTRY = {"id": "siren", "name": "Siren", "remote_source": "mqtt", "device_id": "ropam_c4", "output_id": "out1",
         "command_topic": CMD1, "topic": OUT1, "payload_on": "1", "payload_off": "0", "availability_topic": STAT}


def _config(**more) -> dict:
    return config({**ENTRY, **more}, devices=[device("ropam_c4", "generic")])


class Panel:
    """Switches its output when told, and says so, unless ``deaf``."""

    def __init__(self, broker, deaf: bool = False) -> None:
        self.broker, self.deaf, self.told = broker, deaf, 0

    async def __call__(self) -> None:
        """Carry out what was sent since the last time."""
        await self.broker.settle()
        sent, self.told = self.broker.sent[self.told:], len(self.broker.sent)
        for topic, payload in sent:
            if topic == CMD1 and not self.deaf:
                await self.broker.publish(OUT1, payload, retain=True)
        self.told = len(self.broker.sent)


def _commands(broker) -> list[str]:
    return [payload for topic, payload in broker.sent if topic == CMD1]


@pytest.fixture
async def siren(broker, here):
    broker.retained = {OUT1: "0", STAT: "online"}
    manager = controller(_config(), here)
    await start(manager)
    manager.siren = lambda: manager.outputs.get_output("siren")
    manager.panel = Panel(broker)
    return manager


async def test_it_is_switched_in_the_panels_words_and_shows_what_the_panel_says(broker, siren):
    assert await siren.siren().async_turn_on() is True
    await siren.panel()
    assert siren.siren().state == ON
    await siren.siren().async_toggle()
    await siren.panel()
    await siren.siren().async_toggle()
    await siren.panel()
    assert _commands(broker) == ["1", "0", "1"]
    # Somebody switches it at the panel: the next toggle turns it off, not on again.
    await broker.publish(OUT1, "0", retain=True)
    assert siren.siren().state == OFF
    await siren.siren().async_toggle()
    await broker.settle()
    assert _commands(broker)[-1] == "1"


@pytest.mark.parametrize("connected_first", [True, False])
async def test_the_state_the_broker_holds_is_there_after_a_start(broker, connected_first):
    broker.retained = {OUT1: "1", STAT: "online"}
    client = broker.client("boneio/blk_here")
    manager = controller(_config(), client)  # its device does not exist yet
    if connected_first:
        await broker.connect(client)
        await start(manager)
    else:
        await start(manager)
        await broker.connect(client)
    assert manager.outputs.get_output("siren").state == ON


async def test_what_the_panel_does_not_do_is_not_shown_for_long(broker, siren, monkeypatch, caplog):
    monkeypatch.setattr(mqtt_topics, "CONFIRM_SECONDS", 0.01)
    siren.panel.deaf = True
    await siren.siren().async_turn_on()
    await siren.panel()
    assert siren.siren().state == ON
    await asyncio.sleep(0.03)
    assert siren.siren().state == OFF
    assert "did not turn ON" in caplog.text


async def test_a_command_to_a_panel_that_is_away_is_not_sent_and_an_owed_off_goes_out_later(broker, siren):
    await broker.publish(OUT1, "1", retain=True)
    await broker.publish(STAT, "offline", retain=True)
    output = siren.siren()
    assert output.available is False
    assert await output.async_turn_on() is False
    await output.async_turn_off()
    await broker.settle()
    assert _commands(broker) == [] and output.state == ON

    await broker.publish(STAT, "online", retain=True)
    await asyncio.sleep(0)
    await siren.panel()
    assert _commands(broker) == ["0"] and output.state == OFF and output.available is True


async def test_nothing_is_sent_late_after_the_broker_was_away(broker, here, siren):
    broker.disconnect(here)
    assert await siren.siren().async_turn_on() is False
    await broker.connect(here)
    await broker.settle()
    assert _commands(broker) == [] and siren.siren().state == OFF


@pytest.mark.parametrize("renamed", [False, True])
@pytest.mark.parametrize("reload", ["_reload_remote_outputs", "_reload_remote_devices"])
async def test_a_reload_keeps_the_state_and_one_listener(broker, here, siren, reload, renamed):
    await broker.publish(OUT1, "1", retain=True)
    before = siren.siren()
    entry = siren._config_helper.get_config.return_value["remote_outputs"][0]
    entry["name"] = "Syrena"
    if renamed:
        entry["id"] = "syrena"
    await getattr(siren, reload)()
    output = siren.outputs.get_output(entry["id"])
    assert output is not before and output.name == "Syrena" and output.state == ON
    await broker.publish(OUT1, "0", retain=True)
    assert output.state == OFF and before.state == ON  # the one before hears nothing any more
    assert [len(here._mqtt_energy_listeners[topic]) for topic in (OUT1, STAT)] == [1, 1]


async def test_an_entry_taken_out_is_not_listened_for(broker, here, siren):
    siren._config_helper.get_config.return_value["remote_outputs"] = []
    await siren._reload_remote_outputs()
    assert not {OUT1, STAT} & here._mqtt_energy_listeners.keys()
    assert not {OUT1, STAT} & broker.filters[here]


async def test_a_word_a_hot_reload_hands_over_as_a_number_is_sent_as_text(broker, here):
    manager = controller(_config(payload_on=1, payload_off=0), here)
    await start(manager)
    await manager.outputs.get_output("siren").async_turn_on()
    await broker.settle()
    assert _commands(broker) == ["1"]


async def test_an_action_with_what_only_a_lamp_can_do_is_left_out_and_a_plain_one_runs(broker, siren):
    actions = siren.parse_actions("IN_01", {"single": [
        {"action": "output", "boneio_output": "siren", "action_output": "BRIGHTNESS_UP"},
        {"action": "output", "boneio_output": "siren", "action_output": "ON", "transition": 1},
    ]})["single"]
    assert len(actions) == 1
    await siren._execute_single_action(actions[0], 0)
    await broker.settle()
    assert _commands(broker) == ["1"]


@pytest.mark.parametrize(("kind", "topic"), [("boneio_black", "boneio/x/cmd/output/out1/set"),
                                             ("generic", "x/cmd/output/out1/set")])
async def test_an_output_without_topics_gets_toggle_as_before(broker, here, kind, topic):
    manager = controller(config({"id": "lamp", "remote_source": "mqtt", "device_id": "x", "output_id": "out1"},
                                devices=[device("x", kind)]), here)
    await start(manager)
    output = manager.outputs.get_output("lamp")
    assert isinstance(output, RemoteOutputBase) and output.available is True
    await output.async_toggle()
    await broker.settle()
    assert (topic, "TOGGLE") in broker.sent


@pytest.mark.parametrize(("change", "says"), [
    ({"remote_source": "can"}, "only allowed with remote_source mqtt"),
    ({"output_type": "cover"}, "only allowed with remote_source mqtt"),
    ({"command_topic": None}, "command_topic: required"),
    ({"command_topic": "n64/+/cmd/out/1"}, "pattern"),
    ({"topic": "n64/c4/#"}, "pattern"),
    ({"payload_off": "1"}, "must differ"),
])
def test_what_cannot_work_is_refused(change, says):
    RemoteOutput(**ENTRY)
    with pytest.raises(ValidationError, match=says):
        RemoteOutput(**{key: value for key, value in {**ENTRY, **change}.items() if value is not None})
