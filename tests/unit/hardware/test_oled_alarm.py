"""The controller's own alarms on the display for as long as they stand, and their place among the other notices."""

import asyncio
from itertools import combinations, permutations
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from boneio.components.input.detectors import MultiClickDetector
from boneio.const import LONG, SINGLE
from boneio.core.manager.display import DisplayManager
from boneio.core.manager.overheat_monitor import OverheatMonitor
from boneio.core.manager.supply_monitor import SupplyMonitor
from tests.unit.hardware.test_oled import FakeCanvas, _make_oled, _optional_display_dependencies  # noqa: F401


@pytest.fixture
async def home():
    """A running display with both monitors behind it, as the manager wires them."""
    drawn = []

    class Canvas(FakeCanvas):
        def __enter__(self):
            draw = super().__enter__()
            self.texts = []
            draw.text.side_effect = lambda at, text, **_: self.texts.append((at, text))
            return draw

        def __exit__(self, *_):
            drawn.append(self.texts)

    with patch("boneio.hardware.display.oled.canvas", Canvas):
        oled, _ = _make_oled(asyncio.get_running_loop(), sleep_seconds=30)
        manager = MagicMock(_hardware_errors=[], _topic_prefix="p")
        manager.supply_monitor, manager.overheat_monitor = SupplyMonitor(manager), OverheatMonitor(manager)
        type(manager).raised_alarms = property(
            lambda self: [a for a in (self.supply_monitor, self.overheat_monitor) if a.raised]
        )
        display = DisplayManager.__new__(DisplayManager)
        display._manager, display._oled, display._notices = manager, oled, {}
        oled.on_notice_cleared = display._settle_notices
        manager.alarms_changed = display.show_alarms

        def supply(volts):
            for _ in range(2):
                manager.supply_monitor.observe(volts)

        def heat(celsius):
            manager.overheat_monitor.observe(80)
            manager.overheat_monitor._hot_for = 3600
            manager.overheat_monitor.observe(celsius)

        yield SimpleNamespace(oled=oled, display=display, supply=supply, heat=heat, manager=manager, drawn=drawn,
                              shown=lambda: [text for _, text in drawn[-1]])
        oled.shutdown()


async def _press(oled, click=SINGLE, duration=0.0):
    await oled._handle_button_press(SimpleNamespace(click_type=click, duration=duration))


async def test_each_alarm_has_two_short_lines_and_both_fit(home):
    home.supply(18.3)
    assert home.shown() == ["Warning", "Low supply", "18.3 V, needs 24 V"]
    home.heat(76)
    home.oled._check_notice()
    assert home.shown() == ["Warning", "Low supply", "18.3 V, needs 24 V", "Overheating", "76.0 °C, above 74 °C"]
    home.supply(24)
    home.oled._check_notice()
    assert home.shown() == ["Warning", "Overheating", "76.0 °C, above 74 °C"]


async def test_a_new_value_is_drawn_and_what_is_no_longer_above_the_limit_is_not_said_to_be(home):
    home.heat(76)
    home.manager.overheat_monitor.observe(73.5)
    home.oled._check_notice()
    assert home.shown()[-1] == "73.5 °C, ends at 72 °C"


async def test_it_goes_with_the_alarm_and_the_display_sleeps_again(home):
    home.supply(18.3)
    assert home.oled._cancel_sleep_handle is None
    home.supply(24)
    home.oled._check_notice()
    assert home.oled.notice is None and home.oled._current_screen == "uptime"
    assert home.oled._cancel_sleep_handle is not None


async def test_an_alarm_wakes_a_sleeping_display(home):
    await home.oled._sleep_callback(None)
    home.supply(18.3)
    assert not home.oled._sleep and home.shown()[0] == "Warning"


async def test_the_button_shows_the_other_screens_and_the_alarm_comes_back(home):
    home.supply(18.3)
    await _press(home.oled)
    assert home.oled._current_screen == "uptime"
    home.supply(18.0)       # a new value takes nobody's screen away
    home.oled._check_notice()
    assert home.oled._current_screen == "uptime"
    await home.oled._sleep_callback(None)
    assert home.shown()[-1] == "18.0 V, needs 24 V"


@pytest.mark.parametrize("alarm_first", [True, False])
async def test_the_migration_goes_first_and_gives_the_place_back(home, alarm_first):
    if alarm_first:
        home.supply(18.3)
    home.display.show_migration_progress(40, "Applying migration 1.7.0: x")
    if not alarm_first:
        home.supply(18.3)
    home.oled._check_notice()
    assert home.shown()[0] == "Updating"
    home.display.clear_migration_progress()
    assert home.shown()[:2] == ["Warning", "Low supply"]


#: Every notice, the one that goes first first.
TITLES = {"migration": "Updating", "alarms": "Warning", "setup": "Setup required", "panel": "Panel not working",
          "hang": "Start hangs"}
TOGETHER = [
    (begin, end)
    for size in (2, 3)
    for kinds in combinations(TITLES, size)
    for begin in permutations(kinds)
    for end in permutations(kinds)
]


async def test_the_one_that_matters_most_is_shown_whatever_came_and_went_first(home):
    for begin, end in TOGETHER:
        standing = set()

        def turn(kind, on):
            (standing.add if on else standing.discard)(kind)
            if kind == "migration":
                if on:
                    home.display.show_migration_progress(40, "Applying migration 1.7.0: x")
                else:
                    home.display.clear_migration_progress()
            elif kind == "alarms":
                home.supply(18.3 if on else 24)
            elif on:
                home.display.show_notice(kind, TITLES[kind], lambda: ["text"], lambda: kind in standing)

        for kind, on in [*((kind, True) for kind in begin), *((kind, False) for kind in end)]:
            turn(kind, on)
            home.oled._check_notice()
            first = next((title for kind, title in TITLES.items() if kind in standing), None)
            shown = home.oled.notice and home.oled.notice[0]
            assert shown == first, (begin, end, kind, on)
            assert first is None or home.shown()[0] == first
        assert home.oled._current_screen == "uptime"


async def test_a_notice_that_ends_unseen_does_not_come_back(home):
    needed = [True]
    home.supply(18.3)
    home.display.show_notice("panel", "Panel not working", lambda: ["x"], lambda: needed[0])
    assert home.shown()[0] == "Warning"
    needed[0] = False
    home.supply(24)
    home.oled._check_notice()
    assert home.oled.notice is None


async def test_a_lower_notice_takes_nobody_s_screen_away(home):
    home.supply(18.3)
    await _press(home.oled)
    home.display.show_notice("panel", "Panel not working", lambda: ["x"], lambda: True)
    assert home.oled._current_screen == "uptime"


async def test_nothing_is_drawn_over_the_shutdown_question(home):
    home.supply(18.3)
    await _press(home.oled, LONG, 2.0)
    assert home.shown()[1] == "Shutdown system?"
    home.supply(17.0)
    home.oled._check_notice()
    home.oled.clear_notice()    # and the alarm at once back in its place
    assert home.shown()[1] == "Shutdown system?"


async def test_the_alarm_is_shown_after_a_shutdown_that_was_let_go(home):
    """With the button's own detector: a hold for the question, a second one let go before it is long enough."""
    loop = asyncio.get_running_loop()
    button = MultiClickDetector(loop, lambda click, duration: loop.create_task(_press(home.oled, click, duration)))

    async def hold(seconds):
        button.handle_raw_state(True)
        await asyncio.sleep(seconds)
        button.handle_raw_state(False)
        await asyncio.sleep(0.5)

    await hold(2.5)
    assert home.oled._shutdown_state == "confirm"
    home.oled._shutdown_confirm_timeout = 2.5
    await hold(1.5)
    assert home.shown()[0] == "Shutting down..."
    home.supply(16.0)
    home.oled._check_notice()
    assert home.shown()[0] == "Shutting down..."
    await asyncio.sleep(1.5)
    assert home.shown()[-1] == "16.0 V, needs 24 V"
    assert home.oled._shutdown_state is None


async def test_the_second_hold_still_shuts_down(home, monkeypatch):
    run = MagicMock()
    monkeypatch.setattr("boneio.hardware.display.oled.subprocess.run", run)
    home.oled._shutdown_state = "confirm"
    for duration in (0.5, 1.5, 3.0):
        await _press(home.oled, LONG, duration)
    assert run.call_args.args[0] == ["sudo", "shutdown", "-h", "now"]
    assert home.oled._shutdown_cancel_handle is None


async def test_an_alarm_that_rises_during_the_question_is_shown_after_it(home):
    await _press(home.oled, LONG, 2.0)
    home.supply(18.3)
    assert home.shown()[1] == "Shutdown system?"
    home.oled._cancel_shutdown()
    assert home.shown()[0] == "Warning"


async def test_a_text_that_stands_for_weeks_moves_and_stays_on_the_panel(home, monkeypatch):
    now = SimpleNamespace(at=0.0)
    monkeypatch.setattr("boneio.hardware.display.oled.time", SimpleNamespace(monotonic=lambda: now.at))
    home.supply(18.3)
    home.heat(76)
    home.oled._check_notice()
    places = []
    for minute in range(4):
        now.at = 60.0 * minute
        home.oled._check_notice()
        places.append([at for at, _ in home.drawn[-1]])
    assert len({tuple(place) for place in places}) == 4
    for place in places:
        assert all(1 <= x <= 3 and 1 <= y <= 64 - 9 for x, y in place)
    count = len(home.drawn)
    home.oled._check_notice()
    assert len(home.drawn) == count     # nothing new, nothing sent


def test_without_a_display_nothing_breaks():
    display = DisplayManager.__new__(DisplayManager)
    display._oled, display._manager, display._notices = None, MagicMock(raised_alarms=[object()]), {}
    display.show_alarms()


def test_a_display_error_does_not_reach_the_monitor():
    display = DisplayManager.__new__(DisplayManager)
    display._oled, display._manager = MagicMock(notice=None), MagicMock(raised_alarms=[object()])
    display._notices = {}
    display._oled.show_notice.side_effect = OSError("i2c gone")
    display.show_alarms()
