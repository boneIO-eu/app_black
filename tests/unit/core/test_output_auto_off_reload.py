"""An automatic turn-off or turn-on of an output outlives a reload of the outputs.

A reload builds every local output anew. The turn an old copy still had to do
belongs to the copy registered now, and the durations come from the file as
text, not parsed by the models.

What an output starts with is checked here too: the same start and the same
reload build it.
"""

from __future__ import annotations

import asyncio
import sys
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml

mock_gpiod = MagicMock()
sys.modules.setdefault("gpiod", mock_gpiod)
sys.modules.setdefault("gpiod.line", mock_gpiod.line)

from boneio.core.config.config_helper import ConfigHelper  # noqa: E402
from boneio.core.config.models import load as read_section  # noqa: E402
from boneio.core.manager import outputs as outputs_module  # noqa: E402
from boneio.core.manager.outputs import OutputManager  # noqa: E402
from boneio.integration.interlock import SoftwareInterlockManager  # noqa: E402


class Expander:
    """The pins of one MCP23017 or PCF8575."""

    def __init__(self) -> None:
        self.pins: dict[int, bool] = {}

    def configure_pin_as_output(self, pin_number, value):
        if not 0 <= pin_number <= 15:  # as the driver does
            raise ValueError(f"Pin number must be 0-15, got {pin_number}")
        self.pins[pin_number] = value

    set_pin_value = configure_pin_as_output

    def get_pin_value(self, pin):
        return self.pins[pin]


class Dimmer:
    """The channels of one PCA9685: a new output writes nothing to its own."""

    def __init__(self) -> None:
        self.channels = [SimpleNamespace(duty_cycle=0) for _ in range(16)]


def entry(output_id: str = "stairs", pin: int = 0, **extra) -> dict:
    return {"id": output_id, "kind": "mcp", "mcp_id": "mcp1", "pin": pin, "output_type": "light", **extra}


def pcf_entry(output_id: str = "stairs", pin: int = 0, **extra) -> dict:
    return {"id": output_id, "kind": "pcf", "pcf_id": "pcf1", "pin": pin, "output_type": "light",
            "restore_state": True, **extra}


@pytest.fixture
def controller(tmp_path, monkeypatch):
    """A real output manager reading a real file; ``reload(*entries)`` is what a save does."""
    monkeypatch.setattr(outputs_module, "DISCOVERY_REMOVAL_PAUSE", 0.2)
    path = tmp_path / "config.yaml"
    helper = ConfigHelper(name="black", serial_override="blk0001")
    helper._config_file_path = str(path)
    saved: dict[str, bool] = {}
    groups: list[dict] = []

    outputs = OutputManager.__new__(OutputManager)
    outputs._manager = SimpleNamespace(
        _config_helper=helper,
        _message_bus=MagicMock(),
        _topic_prefix="black",
        _event_bus=MagicMock(
            trigger_event=lambda event: saved.__setitem__(event.entity_id, event.state.state == "ON")
        ),
        _state_manager=SimpleNamespace(
            get=lambda attr_type, attr, default_value=None: saved.get(attr, default_value),
            del_attribute=lambda attr_type, attribute: saved.pop(attribute, None),
            save_attribute=lambda attr_type, attribute, value: saved.__setitem__(attribute, value),
            save_to_the_end=lambda attr_type, attribute, value: saved.__setitem__(attribute, value),
        ),
        publish_ha_discovery=MagicMock(),
        send_message=MagicMock(),
        loop=MagicMock(create_task=lambda coro: coro.close()),
    )
    outputs._outputs = {}
    outputs._configured_output_groups = {}
    outputs._outputs_group = []
    outputs._ha_topics = set()
    outputs._interlock_manager = SoftwareInterlockManager()
    outputs._mcp = {"mcp1": Expander(), "mcp2": Expander()}
    outputs._pcf = {"pcf1": Expander()}
    outputs._pca = {"pca1": Dimmer()}
    outputs.grouped_outputs_by_expander = {"mcp1": {}, "mcp2": {}, "pcf1": {}, "pca1": {}}

    def read(entries):
        path.write_text(yaml.safe_dump(
            {"boneio": {"name": "black"}, "output": list(entries), "output_group": groups}
        ))
        return helper.reload_config()["output"]

    async def reload(*entries):
        read(entries)
        await outputs.reload_outputs()
        return outputs.get_output(entries[0]["id"]) if entries else None

    def start(*entries):
        outputs._initialize_outputs(read(entries))
        return outputs.get_output(entries[0]["id"])

    return SimpleNamespace(
        start=start, reload=reload, outputs=outputs, saved=saved, groups=groups, pcf_pins=outputs._pcf["pcf1"].pins,
        pins=outputs._mcp["mcp1"].pins, pins2=outputs._mcp["mcp2"].pins,
    )


async def until(condition, limit: float = 3.0) -> None:
    end = time.monotonic() + limit
    while not condition():
        assert time.monotonic() < end, "it did not happen"
        await asyncio.sleep(0.01)


async def turned_on(output) -> None:
    """On, and the state event that remembers it sent."""
    await output.async_turn_on()
    await asyncio.sleep(0)


async def test_an_output_turned_on_after_a_reload_turns_off_by_itself(controller):
    light = entry(momentary_turn_on="100ms")
    controller.start(light)
    stairs = await controller.reload(light)

    await stairs.async_turn_on()

    assert controller.pins[0] is True
    await until(lambda: stairs.state == "OFF")
    assert controller.pins[0] is False


async def test_an_output_with_a_duration_that_cannot_be_read_stays_as_it_was(controller):
    stairs = controller.start(entry())
    with pytest.raises(RuntimeError, match="output 'stairs': .*'soon'"):
        await controller.reload(entry(momentary_turn_on="soon"), entry("hall", 1))

    assert set(controller.outputs.get_all_outputs()) == {"stairs", "hall"}
    assert controller.outputs.get_output("stairs") is stairs
    await stairs.async_turn_on()
    assert stairs.state == "ON"


async def test_a_pending_turn_off_is_done_by_the_output_registered_now(controller):
    before = controller.start(entry(momentary_turn_on="500ms"))
    pressed = time.monotonic()
    await turned_on(before)

    stairs = await controller.reload(entry(momentary_turn_on="10s"))
    assert stairs is not before and stairs.state == "ON"

    await until(lambda: stairs.state == "OFF")
    assert 0.45 < time.monotonic() - pressed < 2   # when it was due, not 10 s after the reload
    assert controller.pins[0] is False
    await stairs.async_toggle()
    assert controller.pins[0] is True


async def test_turned_on_again_after_a_reload_it_stays_on_for_the_whole_time(controller):
    light = entry(momentary_turn_on="600ms")
    await turned_on(controller.start(light))
    await asyncio.sleep(0.3)
    stairs = await controller.reload(light)

    pressed = time.monotonic()
    await stairs.async_turn_on()

    await until(lambda: not controller.pins[0])
    assert time.monotonic() - pressed > 0.55


async def test_a_turn_off_by_hand_leaves_nothing_to_take_over(controller):
    light = entry(momentary_turn_on="100ms")
    before = controller.start(light)
    await turned_on(before)
    await before.async_turn_off()
    stairs = await controller.reload(light)

    assert stairs._momentary_due is None


async def test_a_pending_turn_on_is_taken_over_too(controller):
    fridge = entry(momentary_turn_off="300ms")
    before = controller.start(fridge)
    await turned_on(before)
    await before.async_turn_off()
    now = await controller.reload(fridge)

    await until(lambda: now.state == "ON")
    assert controller.pins[0] is True


async def test_a_turn_on_due_while_an_area_change_waits_is_not_undone(controller):
    before = controller.start(entry(momentary_turn_off="50ms", area="cellar"))
    await turned_on(before)
    await before.async_turn_off()

    now = await controller.reload(entry(momentary_turn_off="50ms", area="kitchen"))

    await until(lambda: now.state == "ON")
    assert controller.pins[0] is True


async def test_an_output_renamed_on_its_terminal_is_not_switched_by_the_old_timer(controller):
    await turned_on(controller.start(entry(momentary_turn_on="200ms")))
    renamed = await controller.reload(entry("landing"))
    await renamed.async_turn_on()

    await asyncio.sleep(0.4)

    assert controller.pins[0] is True and renamed.state == "ON"


async def test_a_deleted_output_waiting_to_turn_off_turns_off_now(controller):
    """Nobody would do it later. The same pin of another expander is another terminal."""
    other = entry("other", mcp_id="mcp2")
    controller.start(entry(momentary_turn_on="10s"), other)
    await turned_on(controller.outputs.get_output("stairs"))
    await turned_on(controller.outputs.get_output("other"))

    await controller.reload(other)

    assert controller.pins[0] is False
    assert controller.pins2[0] is True


async def test_a_deleted_output_waiting_to_turn_off_is_off_when_it_is_added_back(controller):
    """It would come on by itself, with no timer to turn it off."""
    light, other = entry(momentary_turn_on="10s", restore_state=True), entry("other", 1)
    await turned_on(controller.start(light, other))
    await controller.reload(other)

    stairs = await controller.reload(light, other)

    assert controller.pins[0] is False and stairs.state == "OFF"


async def test_an_output_that_drives_a_cover_now_is_not_remembered_as_on(controller):
    """Made a light again, it would come on at the next start."""
    await turned_on(controller.start(entry(momentary_turn_on="10s")))
    await controller.reload(entry(output_type="cover"))

    assert controller.pins[0] is False and controller.saved == {"stairs": False}


async def test_an_output_moved_to_another_terminal_takes_its_timer_there(controller):
    await turned_on(controller.start(entry(momentary_turn_on="400ms")))

    stairs = await controller.reload(entry(pin=5, momentary_turn_on="400ms"))

    assert controller.pins == {0: False, 5: True} and controller.saved == {"stairs": True}
    await until(lambda: stairs.state == "OFF")
    assert controller.pins == {0: False, 5: False}


async def test_a_deleted_output_waiting_to_turn_on_stays_off(controller):
    before = controller.start(entry(momentary_turn_off="100ms"), entry("hall", 1))
    await turned_on(before)
    await before.async_turn_off()
    await controller.reload(entry("hall", 1))

    await asyncio.sleep(0.25)

    assert controller.pins[0] is False


async def test_an_output_that_drives_a_cover_now_takes_no_timer_over(controller):
    before = controller.start(entry(momentary_turn_off="100ms"))
    await turned_on(before)
    await before.async_turn_off()
    motor = await controller.reload(entry(output_type="cover"))

    await asyncio.sleep(0.25)

    assert controller.pins[0] is False and motor._momentary_due is None


async def test_turned_on_while_a_timed_turn_off_is_being_sent_it_keeps_its_own_timer(controller):
    """The end of the turn before must not drop the timer armed meanwhile."""
    stairs = controller.start(entry(momentary_turn_on="50ms"))
    send = stairs.async_send_state

    async def pressed_meanwhile():
        stairs.async_send_state = send
        await stairs.async_turn_on()

    await stairs.async_turn_on()
    await asyncio.sleep(0)
    stairs._momentary_turn_on = type(stairs._momentary_turn_on)(seconds=10)
    stairs.async_send_state = pressed_meanwhile
    await until(lambda: stairs.async_send_state is send and stairs.state == "ON")
    await asyncio.sleep(0.05)

    assert stairs._momentary_due is not None and stairs._momentary_action is not None
    stairs._cancel_momentary()


async def test_a_timed_turn_put_off_as_it_fires_is_not_done(controller):
    """Its callback already waits in the loop when the output is turned on again."""
    stairs = controller.start(entry(momentary_turn_on="10s"))
    await stairs.async_turn_on()
    fired = stairs._momentary_due[1]
    await stairs.async_turn_on()
    armed = stairs._momentary_due

    await stairs._momentary_callback(fired, stairs.async_turn_off)

    assert controller.pins[0] is True and stairs._momentary_due == armed
    stairs._cancel_momentary()


@pytest.mark.parametrize("change", [{"id": "landing"}, {"output_type": "cover"}])
async def test_an_output_without_a_timer_does_not_leave_a_led_on(controller, change):
    """A new LED output does not write its channel, so it would shine on for good."""
    led = {"id": "stairs", "kind": "pca", "pca_id": "pca1", "pin": 0, "output_type": "light",
           "percentage_default_brightness": 50}
    await turned_on(controller.start({**led, "momentary_turn_on": "10s"}))

    now = await controller.reload({**led, **change})

    assert now.is_active is False


# A PCF8575 switches a relay on with a low pin.

@pytest.mark.parametrize("on", [True, False])
async def test_a_pcf_output_starts_as_it_was_saved(controller, on):
    controller.saved["stairs"] = on

    stairs = controller.start(pcf_entry())

    assert controller.pcf_pins[0] is not on
    assert stairs.is_active is on and stairs.state == ("ON" if on else "OFF")


@pytest.mark.parametrize("on", [True, False])
async def test_a_pcf_output_keeps_its_state_over_a_reload(controller, on):
    before = controller.start(pcf_entry())
    await (turned_on(before) if on else before.async_turn_off())

    stairs = await controller.reload(pcf_entry())

    assert stairs is not before
    assert stairs.is_active is on and controller.pcf_pins[0] is not on


@pytest.mark.parametrize("output_type", ["cover", "none"])
@pytest.mark.parametrize("saved", [True, False])
async def test_a_pcf_relay_of_a_cover_starts_released(controller, output_type, saved):
    """Also when it is saved as on, from when it was a light."""
    controller.saved["stairs"] = saved

    motor = controller.start(pcf_entry(output_type=output_type))

    assert motor.is_active is False and controller.pcf_pins[0] is True


async def test_interlocked_pcf_outputs_saved_as_on_do_not_both_start_on(controller):
    controller.saved.update(up=True, down=True)

    up = controller.start(pcf_entry("up", interlock_group="gate"), pcf_entry("down", 1, interlock_group="gate"))
    down = controller.outputs.get_output("down")

    assert (up.is_active, down.is_active) == (True, False)
    assert (up.state, down.state) == ("ON", "OFF")


def led_entry(output_id: str = "stairs", pin: int = 0, **extra) -> dict:
    return {"id": output_id, "kind": "pca", "pca_id": "pca1", "pin": pin, "output_type": "light", **extra}


async def test_leds_without_a_default_brightness_start_and_survive_a_reload(controller):
    """The field is optional: the start and a reload both leave it out when it is not set."""
    as_at_start = read_section("output", [led_entry(), entry("hall", 1)])
    controller.start(*as_at_start)

    led = await controller.reload(led_entry(), entry("hall", 1))

    assert set(controller.outputs.get_all_outputs()) == {"stairs", "hall"}
    await led.async_turn_on()
    assert led.brightness == 655 and led.is_active is True   # 1%


async def test_a_led_turns_on_at_its_default_brightness(controller):
    led = controller.start(led_entry(percentage_default_brightness=50))

    await led.async_turn_on()

    assert led.brightness == 32767


# A reload goes on past what fails in it, and says at the end what did.

async def test_an_output_that_cannot_be_built_keeps_the_old_one_and_costs_no_other(controller):
    before = controller.start(entry(interlock_group="gate"), entry("hall", 1))
    await turned_on(before)

    with pytest.raises(RuntimeError, match="stairs"):
        await controller.reload(entry(pin=16), entry("hall", 1), entry("cellar", 2))

    outputs = controller.outputs
    assert set(outputs.get_all_outputs()) == {"stairs", "hall", "cellar"}
    assert outputs.get_output("stairs") is before
    assert outputs.grouped_outputs_by_expander["mcp1"]["stairs"] is before
    assert outputs._interlock_manager.groups == {"gate": {before}}
    assert ("light", "stairs") in outputs._ha_topics
    await turned_on(before)
    assert controller.pins[0] is True
    await before.async_turn_off()
    assert controller.pins[0] is False


async def test_the_old_output_kept_still_turns_off_by_itself(controller):
    before = controller.start(entry(momentary_turn_on="200ms"))
    await turned_on(before)

    with pytest.raises(RuntimeError):
        await controller.reload(entry(pin=16))

    await until(lambda: before.state == "OFF")
    assert controller.pins[0] is False


async def test_the_old_output_is_not_kept_on_a_terminal_another_one_took(controller):
    """Two outputs would switch the one relay."""
    controller.start(entry())

    with pytest.raises(RuntimeError, match="stairs"):
        await controller.reload(entry(pin=16), entry("hall", 0))

    assert set(controller.outputs.get_all_outputs()) == {"hall"}


async def test_a_pin_that_cannot_be_read_does_not_stop_a_reload(controller, monkeypatch):
    before = controller.start(entry(), entry("hall", 1))
    await turned_on(before)
    read, broken = Expander.get_pin_value, [True]

    def get_pin_value(self, pin):
        if broken and pin == 0:
            raise OSError("no answer")
        return read(self, pin)

    monkeypatch.setattr(Expander, "get_pin_value", get_pin_value)
    now = await controller.reload(entry(), entry("hall", 1))
    broken.clear()

    assert now is not before and now.is_active is True


async def test_a_group_that_cannot_be_built_costs_no_other(controller):
    controller.start(entry())
    controller.groups[:] = [{"id": "broken"}, {"id": "all", "outputs": ["stairs"]}]

    with pytest.raises(RuntimeError, match="broken"):
        await controller.reload(entry())

    assert set(controller.outputs.get_all_output_groups()) == {"all"}
    assert controller.outputs.get_output("stairs") is not None


@pytest.mark.parametrize(("bad", "why"), [
    ({"id": "", "kind": "mcp", "mcp_id": "mcp1", "pin": 3, "output_type": "light"}, "output '': no id or name"),
    (entry("far", mcp_id="mcp9"), "output 'far': its expander is not available: mcp 'mcp9'; there are: 'mcp1', 'mcp2'"),
    ({k: v for k, v in entry("far").items() if k != "pin"}, "output 'far': it has no pin"),
    ({"id": "far", "output_type": "light"}, "output 'far': it has no kind"),
    (pcf_entry("far", pin=16), "output 'far': its pin is out of range: on an expander it is a number from 0 to 15"),
    (entry("far", pin=16), "output 'far': its pin is out of range: on an expander it is a number from 0 to 15"),
    (entry("odd", kind="smoke"), "output 'odd': output[0].kind: "),
])
async def test_an_output_left_out_is_told_of(controller, bad, why):
    controller.start(entry())
    with pytest.raises(RuntimeError) as err:
        await controller.reload(entry(), bad)
    assert str(err.value).startswith(why)
    if "smoke" not in str(bad):
        assert err.value.reason.for_readers.startswith(why)  # an agent corrects it by this
    assert set(controller.outputs.get_all_outputs()) == {"stairs"}


async def test_a_buzzer_needs_no_pin(controller, monkeypatch):
    """What is said is what went wrong."""
    monkeypatch.setattr(outputs_module, "BuzzerOutput", MagicMock(side_effect=OSError("no such led")))
    controller.start(entry())
    with pytest.raises(RuntimeError) as err:
        await controller.reload(entry(), {"id": "far", "kind": "buzzer", "output_type": "switch"})
    assert str(err.value) == "output 'far': no such led"


def buzzer(tmp_path, name: str = "led", **extra) -> dict:
    return {"id": "bell", "kind": "buzzer", "output_type": "switch", "sysfs_path": str(tmp_path / name), **extra}


@pytest.mark.parametrize("after", ["same", "another pin", "gone", "a relay"])
async def test_a_reload_ends_a_melody_with_the_pin_off(controller, tmp_path, after):
    controller.start(buzzer(tmp_path))
    bell = controller.outputs.get_output("bell")
    assert bell.play_melody("error") is None
    led = tmp_path / "led"
    await until(lambda: led.read_text() == "1")

    entries = {"same": [buzzer(tmp_path)], "another pin": [buzzer(tmp_path, "led2")], "gone": [entry()],
               "a relay": [entry("bell")]}[after]
    await controller.reload(*entries)

    assert led.read_text() == "0"
    await asyncio.sleep(0.6)  # past what the melody would have written
    assert led.read_text() == "0"
    if after == "gone":
        assert bell.play_melody("click") == "gone"
    now = controller.outputs.get_output("bell")
    assert now is None or (now.state == "OFF" and not now.is_active)


async def test_a_reload_leaves_a_melody_of_a_buzzer_that_stays_as_it_was(controller, tmp_path):
    bell = controller.start(buzzer(tmp_path))
    bell.play_melody("error")
    with pytest.raises(RuntimeError):
        await controller.reload(buzzer(tmp_path, momentary_turn_on="soon"))
    assert controller.outputs.get_output("bell") is bell
    assert bell._pin._playing is not None
    bell.stop_melody()


async def test_an_output_on_a_terminal_in_use_says_whose_it_is(controller, monkeypatch):
    """When the driver refuses it; an agent reads why, and not the driver's own words."""
    controller.start(entry())
    configure = Expander.configure_pin_as_output

    def taken(self, pin_number, value):
        if pin_number in self.pins and "hall" in controller.outputs._outputs:
            raise OSError("busy")
        configure(self, pin_number, value)

    monkeypatch.setattr(Expander, "configure_pin_as_output", taken)
    controller.pins.clear()
    with pytest.raises(RuntimeError) as err:
        await controller.reload(entry("hall", 5), entry("far", 5))
    assert err.value.reason.for_readers == "output 'far': output 'hall' is on this terminal already"


async def test_a_group_says_which_of_its_outputs_it_is_without(controller):
    controller.start(entry())
    controller.groups[:] = [{"id": "all", "outputs": ["stairs", "gone"]}, {"id": "none", "outputs": ["gone"]}]

    with pytest.raises(RuntimeError) as err:
        await controller.reload(entry())

    assert str(err.value) == ("output group 'all': output 'gone' not found; output group 'none': output 'gone' not found; "
                              "output group 'none': no output is left in it")
    assert set(controller.outputs.get_all_output_groups()) == {"all"}


async def test_a_holder_that_could_not_take_the_new_outputs_is_told_of(controller):
    controller.start(entry())
    controller.outputs._manager.covers = MagicMock(rebind_outputs=MagicMock(side_effect=ValueError("no relay")))
    with pytest.raises(RuntimeError, match="covers: no relay"):
        await controller.reload(entry())


# ── A cover's relays ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("make, pins, on", [(entry, "pins", True), (pcf_entry, "pcf_pins", False)])
async def test_a_moving_cover_goes_on_when_an_output_is_saved(controller, make, pins, on):
    up = make("blind_up", 1, output_type="cover")
    relay = controller.start(up, make("lamp", 0, name="Lamp"))
    relay.turn_on()

    await controller.reload({**up, "name": "Blind up"}, make("lamp", 0, name="Hall"))

    # The movement holds the relay it started with, and will turn it off.
    assert controller.outputs.get_output("blind_up") is relay
    assert getattr(controller, pins)[1] is on
    assert relay.name == "Blind up"
    relay.turn_off()
    assert getattr(controller, pins)[1] is not on


async def test_a_cover_relay_takes_its_new_interlock_group(controller):
    up, down = entry("up", 1, output_type="cover"), entry("down", 2, output_type="cover")
    controller.start(up, down)

    up_relay = await controller.reload({**up, "interlock_group": "blind"}, {**down, "interlock_group": "blind"})

    assert controller.outputs._interlock_manager.groups["blind"] == {up_relay, controller.outputs.get_output("down")}
    assert up_relay._interlock_groups == ["blind"]


@pytest.mark.parametrize("change", [{"pin": 3}, {"mcp_id": "mcp2"}, {"output_type": "light"}])
async def test_a_cover_relay_that_is_something_else_now_is_built_anew(controller, change):
    up = entry("up", 1, output_type="cover")
    relay = controller.start(up)

    assert await controller.reload({**up, **change}) is not relay
