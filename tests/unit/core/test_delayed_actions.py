"""Tests for delayed action execution and cancellation.

Covers the delay/delay_cancel_on system used by motion sensor patterns:
- execute_actions with delay schedules a task instead of executing immediately
- cancel_delayed_actions cancels all pending tasks for an input
- InputManager._cancel_delayed_if_matching cancels when event matches delay_cancel_on
- _execute_single_action dispatches each action type correctly
"""

from __future__ import annotations

import asyncio
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# Mock gpiod before importing boneio modules
mock_gpiod = MagicMock()
mock_gpiod.line = MagicMock()
mock_gpiod.line.Bias = MagicMock()
mock_gpiod.line.Direction = MagicMock()
mock_gpiod.line.Edge = MagicMock()
mock_gpiod.EdgeEvent = MagicMock()
mock_gpiod.LineRequest = MagicMock()
sys.modules.setdefault("gpiod", mock_gpiod)
sys.modules.setdefault("gpiod.line", mock_gpiod.line)

from boneio.const import INPUT_SENSOR, LONG, PRESSED, RELEASED, SINGLE
from boneio.models import InputState
from boneio.models.events import InputEvent


class MockInput:
    """Minimal mock of a binary sensor input for testing delay cancel logic."""

    def __init__(self, id: str, name: str, actions: dict | None = None):
        self._id = id
        self._name = name
        self._input_type = INPUT_SENSOR
        self._actions = actions or {}
        self._mqtt_sequences = {}

    @property
    def id(self) -> str:
        return self._id

    @property
    def name(self) -> str:
        return self._name

    @property
    def input_type(self) -> str:
        return self._input_type

    @property
    def mqtt_sequences(self) -> dict:
        return self._mqtt_sequences

    def get_actions_of_click(self, click_type: str) -> list:
        return self._actions.get(click_type, [])

    def should_publish_sequence_to_mqtt(self, sequence_type: str) -> bool:
        return False


def _make_event(entity_id: str, click_type: str) -> InputEvent:
    """Helper to create an InputEvent for testing."""
    return InputEvent(
        entity_id=entity_id,
        click_type=click_type,
        duration=None,
        state=InputState(
            name="Test",
            pin="P8_30",
            state=click_type,
            type=INPUT_SENSOR,
            timestamp=1234567890.0,
            boneio_input=entity_id,
            area=None,
        ),
    )


# ---------------------------------------------------------------------------
# Manager.execute_actions — delay support
# ---------------------------------------------------------------------------


class TestExecuteActionsDelay:
    """Tests for Manager.execute_actions with delay field."""

    @pytest.fixture
    def manager(self):
        """Create a minimal Manager mock with the real execute_actions method."""
        from boneio.core.manager.manager import Manager

        mgr = MagicMock(spec=Manager)
        mgr._pending_delayed_actions = {}
        mgr.send_message = MagicMock()
        mgr.outputs = MagicMock()
        mgr.covers = MagicMock()
        mgr.remote_devices = MagicMock()

        # Bind real methods
        mgr.execute_actions = Manager.execute_actions.__get__(mgr, Manager)
        mgr._execute_single_action = Manager._execute_single_action.__get__(mgr, Manager)
        mgr._run_delayed_action = Manager._run_delayed_action.__get__(mgr, Manager)
        mgr.cancel_delayed_actions = Manager.cancel_delayed_actions.__get__(mgr, Manager)
        mgr._resolve_entity_state = MagicMock(return_value=None)
        return mgr

    @pytest.mark.asyncio
    async def test_action_without_delay_executes_immediately(self, manager):
        """Actions without delay field should execute immediately."""
        mock_output = MagicMock()
        mock_output.name = "OUT_01"
        mock_output.turn_on = AsyncMock()
        manager.outputs.get_output.return_value = mock_output
        manager.outputs.get_output_group.return_value = None

        actions = [{"action": "output", "pin": "OUT_01", "action_to_execute": "turn_on"}]
        executed = await manager.execute_actions(actions=actions, input_id="in_01")

        assert 0 in executed
        mock_output.turn_on.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_action_with_delay_schedules_task(self, manager):
        """Actions with delay should schedule a task, not execute immediately."""
        mock_output = MagicMock()
        mock_output.name = "OUT_01"
        mock_output.turn_off = AsyncMock()
        manager.outputs.get_output.return_value = mock_output
        manager.outputs.get_output_group.return_value = None

        actions = [
            {
                "action": "output",
                "pin": "OUT_01",
                "action_to_execute": "turn_off",
                "delay": 120.0,  # 2 minutes
            }
        ]

        executed = await manager.execute_actions(actions=actions, input_id="motion_01")

        # Counted as executed once scheduled, so a held button does not
        # schedule it again on its next long event
        assert 0 in executed
        # Should NOT have been called yet
        mock_output.turn_off.assert_not_awaited()
        # Should have a pending task
        assert "motion_01" in manager._pending_delayed_actions
        assert len(manager._pending_delayed_actions["motion_01"]) == 1

        # Clean up
        for task in manager._pending_delayed_actions.get("motion_01", []):
            task.cancel()
        await asyncio.sleep(0.01)

    @pytest.mark.asyncio
    async def test_action_with_delay_no_input_id_executes_immediately(self, manager):
        """Delay is ignored when input_id is not provided (e.g. test-action API)."""
        mock_output = MagicMock()
        mock_output.name = "OUT_01"
        mock_output.turn_off = AsyncMock()
        manager.outputs.get_output.return_value = mock_output
        manager.outputs.get_output_group.return_value = None

        actions = [
            {
                "action": "output",
                "pin": "OUT_01",
                "action_to_execute": "turn_off",
                "delay": 120.0,
            }
        ]

        # No input_id => delay should be ignored
        executed = await manager.execute_actions(actions=actions)

        assert 0 in executed
        mock_output.turn_off.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_delayed_action_executes_after_sleep(self, manager):
        """Delayed action should execute after the sleep completes."""
        mock_output = MagicMock()
        mock_output.name = "OUT_01"
        mock_output.turn_off = AsyncMock()
        manager.outputs.get_output.return_value = mock_output
        manager.outputs.get_output_group.return_value = None

        actions = [
            {
                "action": "output",
                "pin": "OUT_01",
                "action_to_execute": "turn_off",
                "delay": 0.05,  # 50ms for fast test
            }
        ]

        await manager.execute_actions(actions=actions, input_id="motion_01")
        mock_output.turn_off.assert_not_awaited()

        # Wait for the delay to complete
        await asyncio.sleep(0.15)

        mock_output.turn_off.assert_awaited_once()
        # Pending tasks should be cleaned up
        assert "motion_01" not in manager._pending_delayed_actions


    @pytest.mark.asyncio
    async def test_one_click_runs_a_sequence(self, manager):
        """A now, B after a delay, C after a longer one — each counted from
        the click, not from the action before it."""
        ran: list[str] = []

        def output(pin):
            out = MagicMock()
            out.name = pin

            async def turn_on(*args, **kwargs):
                ran.append(pin)

            out.turn_on = turn_on
            return out

        manager.outputs.get_output.side_effect = output
        manager.outputs.get_output_group.return_value = None
        actions = [
            {"action": "output", "pin": "A", "action_to_execute": "turn_on"},
            {"action": "output", "pin": "C", "action_to_execute": "turn_on", "delay": 0.1},
            {"action": "output", "pin": "B", "action_to_execute": "turn_on", "delay": 0.05},
        ]

        await manager.execute_actions(actions=actions, input_id="button_01")
        assert ran == ["A"]
        await asyncio.sleep(0.075)
        assert ran == ["A", "B"]
        await asyncio.sleep(0.075)
        assert ran == ["A", "B", "C"]
        assert "button_01" not in manager._pending_delayed_actions

    @pytest.mark.asyncio
    async def test_a_held_button_schedules_its_delayed_action_once(self, manager):
        """A long press sends a long event every tick of the hold."""
        mock_output = MagicMock()
        mock_output.name = "OUT_01"
        mock_output.turn_on = AsyncMock()
        manager.outputs.get_output.return_value = mock_output
        manager.outputs.get_output_group.return_value = None
        actions = [{"action": "output", "pin": "OUT_01", "action_to_execute": "turn_on", "delay": 0.05}]

        executed: set[int] = set()
        for duration in (0.8, 1.0, 1.2):
            executed = await manager.execute_actions(
                actions=actions, duration=duration, executed_actions=executed, input_id="button_01"
            )

        assert len(manager._pending_delayed_actions["button_01"]) == 1
        await asyncio.sleep(0.1)
        mock_output.turn_on.assert_awaited_once()


# ---------------------------------------------------------------------------
# Manager.cancel_delayed_actions
# ---------------------------------------------------------------------------


class TestCancelDelayedActions:
    """Tests for Manager.cancel_delayed_actions."""

    @pytest.fixture
    def manager(self):
        from boneio.core.manager.manager import Manager

        mgr = MagicMock(spec=Manager)
        mgr._pending_delayed_actions = {}
        mgr.cancel_delayed_actions = Manager.cancel_delayed_actions.__get__(mgr, Manager)
        return mgr

    async def test_cancel_with_no_pending_returns_zero(self, manager):
        """Cancelling with no pending tasks should return 0."""
        result = manager.cancel_delayed_actions("unknown_input")
        assert result == 0

    async def test_cancel_pending_tasks(self, manager):
        """Should cancel all pending tasks for the input and return count."""
        task1 = MagicMock()
        task1.done.return_value = False
        task2 = MagicMock()
        task2.done.return_value = False
        manager._pending_delayed_actions["in_01"] = [task1, task2]

        result = manager.cancel_delayed_actions("in_01")

        assert result == 2
        task1.cancel.assert_called_once()
        task2.cancel.assert_called_once()
        assert "in_01" not in manager._pending_delayed_actions

    async def test_cancel_skips_done_tasks(self, manager):
        """Tasks that are already done should not be cancelled."""
        done_task = MagicMock()
        done_task.done.return_value = True
        pending_task = MagicMock()
        pending_task.done.return_value = False
        manager._pending_delayed_actions["in_01"] = [done_task, pending_task]

        result = manager.cancel_delayed_actions("in_01")

        assert result == 1
        done_task.cancel.assert_not_called()
        pending_task.cancel.assert_called_once()


# ---------------------------------------------------------------------------
# Manager._run_delayed_action — cancellation handling
# ---------------------------------------------------------------------------


class TestRunDelayedAction:
    """Tests for Manager._run_delayed_action."""

    @pytest.fixture
    def manager(self):
        from boneio.core.manager.manager import Manager

        mgr = MagicMock(spec=Manager)
        mgr._pending_delayed_actions = {}
        mgr._execute_single_action = AsyncMock()
        mgr._run_delayed_action = Manager._run_delayed_action.__get__(mgr, Manager)
        return mgr

    @pytest.mark.asyncio
    async def test_cancelled_task_does_not_execute(self, manager):
        """A cancelled delayed action should not execute _execute_single_action."""
        action_def = {"action": "output", "pin": "OUT_01", "action_to_execute": "turn_off"}

        task = asyncio.create_task(manager._run_delayed_action("in_01", action_def, 10.0))
        manager._pending_delayed_actions["in_01"] = [task]

        await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.sleep(0.01)

        manager._execute_single_action.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_completed_task_executes_action(self, manager):
        """A non-cancelled delayed action should execute _execute_single_action."""
        action_def = {"action": "output", "pin": "OUT_01", "action_to_execute": "turn_off"}

        task = asyncio.create_task(manager._run_delayed_action("in_01", action_def, 0.02))
        manager._pending_delayed_actions["in_01"] = [task]

        await asyncio.sleep(0.1)

        manager._execute_single_action.assert_awaited_once_with(action_def, 0)

    @pytest.mark.asyncio
    async def test_cleanup_removes_done_tasks(self, manager):
        """After execution, the task should be cleaned up from pending list."""
        action_def = {"action": "output", "pin": "OUT_01", "action_to_execute": "turn_off"}

        task = asyncio.create_task(manager._run_delayed_action("in_01", action_def, 0.02))
        manager._pending_delayed_actions["in_01"] = [task]

        await asyncio.sleep(0.1)

        # Should have been cleaned up
        assert "in_01" not in manager._pending_delayed_actions


class TestCancelOnlyWhileWaiting:
    """A cancel stops the wait, never an action already running."""

    @pytest.mark.asyncio
    async def test_a_cancel_during_the_action_lets_it_finish(self):
        from boneio.core.manager.manager import Manager

        mgr = MagicMock(spec=Manager)
        mgr._pending_delayed_actions = {}
        finished = []

        async def slow_action(action, idx=0):
            await asyncio.sleep(0.05)
            finished.append(idx)

        mgr._execute_single_action = slow_action
        mgr._run_delayed_action = Manager._run_delayed_action.__get__(mgr, Manager)
        mgr.cancel_delayed_actions = Manager.cancel_delayed_actions.__get__(mgr, Manager)

        task = asyncio.create_task(mgr._run_delayed_action("sw", {"action": "virtual_switch"}, 0.01, 3))
        mgr._pending_delayed_actions["sw"] = [task]
        await asyncio.sleep(0.03)  # the wait is over, the action is running
        assert mgr.cancel_delayed_actions("sw") == 0
        await task
        assert finished == [3]


class TestReloadCancelsDelaysOfChangedInputs:
    """A reload cancels what an input scheduled once it is gone or its actions changed."""

    def _manager(self, inputs):
        from boneio.core.manager.manager import Manager

        mgr = MagicMock(spec=Manager)
        mgr.inputs = MagicMock()
        mgr.inputs._inputs = inputs
        mgr._pending_delayed_actions = {"kept": [MagicMock()], "changed": [MagicMock()], "gone": [MagicMock()]}
        mgr._actions_of_inputs_with_delays = Manager._actions_of_inputs_with_delays.__get__(mgr, Manager)
        return mgr

    def test_only_gone_and_changed_inputs_are_compared_as_different(self):
        from boneio.core.manager.manager import _plain_actions

        same = {"single": [{"action": "output", "delay": 3, "_compiled_conditions": object()}]}
        before = self._manager({
            "kept": MockInput("kept", "K", same),
            "changed": MockInput("changed", "C", same),
            "gone": MockInput("gone", "G", same),
        })._actions_of_inputs_with_delays()
        after = {
            "kept": {"single": [{"action": "output", "delay": 3, "_compiled_conditions": object()}]},
            "changed": {"single": [{"action": "output", "delay": 5}]},
        }
        differ = sorted(k for k, v in before.items() if _plain_actions(after.get(k)) != v)
        assert differ == ["changed", "gone"]


# ---------------------------------------------------------------------------
# InputManager._cancel_delayed_if_matching
# ---------------------------------------------------------------------------


class TestCancelDelayedIfMatching:
    """Tests for InputManager._cancel_delayed_if_matching."""

    @pytest.fixture
    def mock_manager(self):
        manager = MagicMock()
        manager.send_message = MagicMock()
        manager._config_helper = MagicMock()
        manager._config_helper.topic_prefix = "boneio"
        manager.execute_actions = AsyncMock(return_value=set())
        manager._pending_delayed_actions = {}
        manager.cancel_delayed_actions = MagicMock(return_value=0)
        return manager

    @pytest.fixture
    def input_manager(self, mock_manager):
        from boneio.core.manager.inputs import InputManager

        with patch.object(InputManager, "_configure_inputs"):
            with patch.object(InputManager, "__init__", lambda self, *args, **kwargs: None):
                im = InputManager.__new__(InputManager)
                im._manager = mock_manager
                im._inputs = {}
                im._event_pins = []
                im._binary_pins = []
                im._long_press_mqtt_last_ts = {}
                im._holds = {}
                im._held_sequences = {}
                im._muted_until = {}
                return im

    def test_no_pending_tasks_does_nothing(self, input_manager, mock_manager):
        """When no pending tasks exist, cancel should not be called."""
        sensor = MockInput(
            id="in_01",
            name="Motion",
            actions={
                RELEASED: [{"action": "output", "pin": "OUT_01", "delay": 120, "delay_cancel_on": ["pressed"]}],
            },
        )

        input_manager._cancel_delayed_if_matching(sensor, "in_01", PRESSED)
        mock_manager.cancel_delayed_actions.assert_not_called()

    def test_matching_event_cancels_pending(self, input_manager, mock_manager):
        """When pending tasks exist and event matches delay_cancel_on, cancel should be called."""
        sensor = MockInput(
            id="in_01",
            name="Motion",
            actions={
                PRESSED: [{"action": "output", "pin": "OUT_01", "action_to_execute": "turn_on"}],
                RELEASED: [{"action": "output", "pin": "OUT_01", "delay": 120, "delay_cancel_on": ["pressed"]}],
            },
        )

        # Simulate pending task
        mock_manager._pending_delayed_actions["in_01"] = [MagicMock()]

        input_manager._cancel_delayed_if_matching(sensor, "in_01", PRESSED)
        mock_manager.cancel_delayed_actions.assert_called_once_with("in_01")

    def test_non_matching_event_does_not_cancel(self, input_manager, mock_manager):
        """When event does not match any delay_cancel_on, cancel should not be called."""
        sensor = MockInput(
            id="in_01",
            name="Motion",
            actions={
                PRESSED: [{"action": "output", "pin": "OUT_01"}],
                RELEASED: [{"action": "output", "pin": "OUT_01", "delay": 120, "delay_cancel_on": ["pressed"]}],
            },
        )

        # Simulate pending task
        mock_manager._pending_delayed_actions["in_01"] = [MagicMock()]

        # "released" is NOT in delay_cancel_on (only "pressed" is)
        input_manager._cancel_delayed_if_matching(sensor, "in_01", RELEASED)
        mock_manager.cancel_delayed_actions.assert_not_called()


# ---------------------------------------------------------------------------
# Integration: handle_input_event with delay flow
# ---------------------------------------------------------------------------


class TestHandleInputEventDelayIntegration:
    """Integration tests for the full delay flow through handle_input_event."""

    @pytest.fixture
    def mock_manager(self):
        manager = MagicMock()
        manager.send_message = MagicMock()
        manager._config_helper = MagicMock()
        manager._config_helper.topic_prefix = "boneio"
        manager.execute_actions = AsyncMock(return_value=set())
        manager.templates = MagicMock()
        manager.templates.on_input_event = MagicMock()
        manager._pending_delayed_actions = {}
        manager.cancel_delayed_actions = MagicMock(return_value=0)
        return manager

    @pytest.fixture
    def input_manager(self, mock_manager):
        from boneio.core.manager.inputs import InputManager

        with patch.object(InputManager, "_configure_inputs"):
            with patch.object(InputManager, "__init__", lambda self, *args, **kwargs: None):
                im = InputManager.__new__(InputManager)
                im._manager = mock_manager
                im._inputs = {}
                im._event_pins = []
                im._binary_pins = []
                im._long_press_mqtt_last_ts = {}
                im._holds = {}
                im._held_sequences = {}
                im._muted_until = {}
                return im

    @pytest.mark.asyncio
    async def test_a_hold_cancels_once_not_on_every_tick(self, input_manager, mock_manager):
        """With delay_cancel_on [long], the first long event of a hold cancels;
        the ticks after it must not cancel what that first event scheduled."""
        button = MockInput(
            id="btn",
            name="Button",
            actions={
                SINGLE: [{"action": "output", "pin": "OUT_02", "delay": 3, "delay_cancel_on": ["long"]}],
                LONG: [{"action": "output", "pin": "OUT_03", "delay": 2}],
            },
        )
        input_manager._inputs["btn"] = button
        mock_manager._pending_delayed_actions["btn"] = [MagicMock()]

        for duration in (1.0, 1.2, 1.4):
            event = _make_event("btn", LONG)
            event.duration = duration
            await input_manager.handle_input_event(event)

        mock_manager.cancel_delayed_actions.assert_called_once_with("btn")

    @pytest.mark.asyncio
    async def test_pressed_event_passes_input_id(self, input_manager, mock_manager):
        """handle_input_event should pass input_id to execute_actions."""
        sensor = MockInput(
            id="motion_01",
            name="PIR",
            actions={
                PRESSED: [{"action": "output", "pin": "OUT_01", "action_to_execute": "turn_on"}],
            },
        )
        input_manager._inputs["motion_01"] = sensor

        event = _make_event("motion_01", PRESSED)
        await input_manager.handle_input_event(event)

        mock_manager.execute_actions.assert_called_once()
        call_kwargs = mock_manager.execute_actions.call_args.kwargs
        assert call_kwargs["input_id"] == "motion_01"

    @pytest.mark.asyncio
    async def test_released_cancels_then_executes(self, input_manager, mock_manager):
        """Released event should first check cancel, then execute actions."""
        sensor = MockInput(
            id="motion_01",
            name="PIR",
            actions={
                PRESSED: [{"action": "output", "pin": "OUT_01", "action_to_execute": "turn_on"}],
                RELEASED: [
                    {
                        "action": "output",
                        "pin": "OUT_01",
                        "action_to_execute": "turn_off",
                        "delay": 120,
                        "delay_cancel_on": ["pressed"],
                    }
                ],
            },
        )
        input_manager._inputs["motion_01"] = sensor

        event = _make_event("motion_01", RELEASED)
        await input_manager.handle_input_event(event)

        # Should have called execute_actions with the released actions
        mock_manager.execute_actions.assert_called_once()
        call_kwargs = mock_manager.execute_actions.call_args.kwargs
        assert call_kwargs["input_id"] == "motion_01"

    @pytest.mark.asyncio
    async def test_pressed_cancels_pending_delayed(self, input_manager, mock_manager):
        """Pressed event should cancel pending delayed OFF actions."""
        sensor = MockInput(
            id="motion_01",
            name="PIR",
            actions={
                PRESSED: [{"action": "output", "pin": "OUT_01", "action_to_execute": "turn_on"}],
                RELEASED: [
                    {
                        "action": "output",
                        "pin": "OUT_01",
                        "action_to_execute": "turn_off",
                        "delay": 120,
                        "delay_cancel_on": ["pressed"],
                    }
                ],
            },
        )
        input_manager._inputs["motion_01"] = sensor

        # Simulate a pending delayed task from a previous "released" event
        mock_manager._pending_delayed_actions["motion_01"] = [MagicMock()]

        event = _make_event("motion_01", PRESSED)
        await input_manager.handle_input_event(event)

        # The cancel should have been called
        mock_manager.cancel_delayed_actions.assert_called_once_with("motion_01")


class TestProbability:
    """`probability` on an action: run it only some of the time.

    For presence simulation. `jitter` randomises *when* a step happens; this
    randomises *whether*, which is the difference between lights on a timer and
    somebody living there.
    """

    @staticmethod
    def _manager(monkeypatch, draws):
        """A manager whose randomness is a list of numbers we choose."""
        from boneio.core.manager.manager import Manager

        manager = MagicMock(spec=Manager)
        manager.ran = []

        async def single(action_definition, idx=0):
            manager.ran.append(action_definition)

        manager._execute_single_action = single
        manager._resolve_entity_state = lambda *a, **kw: None
        manager._pending_delayed_actions = {}
        sequence = iter(draws)
        monkeypatch.setattr(
            "boneio.core.manager.manager.random.random", lambda: next(sequence)
        )
        return manager

    @pytest.mark.asyncio
    async def test_a_low_draw_runs_it(self, monkeypatch):
        from boneio.core.manager.manager import Manager

        manager = self._manager(monkeypatch, [0.1])
        await Manager.execute_actions(
            manager, [{"action": "mqtt", "topic": "t", "probability": 0.7}]
        )
        assert len(manager.ran) == 1

    @pytest.mark.asyncio
    async def test_a_high_draw_skips_it(self, monkeypatch):
        from boneio.core.manager.manager import Manager

        manager = self._manager(monkeypatch, [0.9])
        await Manager.execute_actions(
            manager, [{"action": "mqtt", "topic": "t", "probability": 0.7}]
        )
        assert manager.ran == []

    @pytest.mark.asyncio
    async def test_no_probability_always_runs(self, monkeypatch):
        """And draws nothing — the iterator would raise if it were consumed."""
        from boneio.core.manager.manager import Manager

        manager = self._manager(monkeypatch, [])
        await Manager.execute_actions(manager, [{"action": "mqtt", "topic": "t"}])
        assert len(manager.ran) == 1

    @pytest.mark.asyncio
    async def test_probability_one_does_not_draw(self, monkeypatch):
        from boneio.core.manager.manager import Manager

        manager = self._manager(monkeypatch, [])
        await Manager.execute_actions(
            manager, [{"action": "mqtt", "topic": "t", "probability": 1}]
        )
        assert len(manager.ran) == 1

    @pytest.mark.asyncio
    async def test_a_false_condition_wins_over_the_draw(self, monkeypatch):
        """The draw happens after the conditions, so it is not burned on a
        firing that was never going to happen."""
        from boneio.core.manager.action_conditions import precompile_conditions
        from boneio.core.manager.manager import Manager

        manager = self._manager(monkeypatch, [])
        action = {
            "action": "mqtt",
            "topic": "t",
            "probability": 0.99,
            "condition": {"type": "time", "after": "23:59", "before": "23:59"},
        }
        action["_compiled_conditions"] = precompile_conditions(action)
        await Manager.execute_actions(manager, [action])
        assert manager.ran == []
