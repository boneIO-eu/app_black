"""Usage history: on by default, counts only changes, forgets when turned off.

It records when somebody is at home, so what matters most is what it does
not do: nothing while off, nothing finer than an hour, nothing kept after
it is switched off - and a summary a model can read in a few hundred tokens.
"""

from __future__ import annotations

import json
import os
import stat
import threading
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from boneio.core.auth.api_keys import KeyScope
from boneio.core.manager import usage_history as module
from boneio.core.manager.usage_history import UsageHistory
from boneio.webui.middleware import policy


def output(entity, state, kind="light"):
    return SimpleNamespace(event_type="output", entity_id=entity,
                           state=SimpleNamespace(name=entity.title(), state=state, type=kind))


def cover(entity, operation):
    return SimpleNamespace(event_type="cover", entity_id=entity,
                           state=SimpleNamespace(name=entity.title(), current_operation=operation))


def click(entity, click_type):
    return SimpleNamespace(event_type="input", entity_id=entity, click_type=click_type,
                           state=SimpleNamespace(name=entity.title()))


@pytest.fixture
def history(tmp_path):
    return UsageHistory(MagicMock(), tmp_path / module.FILENAME)


def test_on_by_default(history):
    history.configure(None)
    history._on_event(output("out_01", "ON"))
    assert history.summary()["entities"][0]["id"] == "out_01"


def test_turned_off_records_nothing(history):
    history.configure({"enabled": False})
    history._on_event(output("out_01", "ON"))
    history.persist()
    assert history.summary() == {"enabled": False}
    assert not history._path.exists()


def test_it_counts_changes_by_hour_and_the_time_spent_on(history, monkeypatch):
    history.configure({"enabled": True, "days": 30})
    clock = [1000.0, 1600.0]  # on, then off ten minutes later
    monkeypatch.setattr(history, "_now_s", lambda: clock.pop(0) if len(clock) > 1 else clock[0])
    for event in (output("out_01", "ON"), output("out_01", "ON"),  # the second is a republish
                  output("out_01", "OFF"), output("relay", "ON", kind="cover"),
                  cover("salon", "opening"), cover("salon", "opening"), cover("salon", "idle"),
                  click("in_03", "single"), click("in_03", "pressed")):
        history._on_event(event)
    summary = history.summary(days=1)
    entities = {e["id"]: e for e in summary["entities"]}
    assert set(entities) == {"out_01", "salon", "in_03"}  # a cover's relay is the cover's
    part = "weekend" if date.today().weekday() >= 5 else "weekday"
    assert entities["out_01"]["on"][part]["count"] == 1
    assert entities["out_01"]["average_on_minutes"] == 10.0
    assert entities["salon"]["open"][part]["count"] == 1
    assert entities["in_03"]["single"][part]["busiest_hours"] == [datetime.now().hour]
    assert "pressed" not in entities["in_03"]


def test_it_keeps_its_days_in_a_private_file_and_drops_old_ones(history):
    history.configure({"enabled": True, "days": 7})
    old = (date.today() - timedelta(days=10)).isoformat()
    history._data[old] = {"output:x": {"on": {"8": 1}}}
    history._on_event(output("out_01", "ON"))
    history.persist()
    saved = json.loads(history._path.read_text())
    assert old not in saved["days"] and date.today().isoformat() in saved["days"]
    assert stat.S_IMODE(os.stat(history._path).st_mode) == 0o600


def test_turning_it_off_forgets_everything(history):
    history.configure({"enabled": True})
    history._on_event(output("out_01", "ON"))
    history.persist()
    assert history._path.exists()
    history.configure({"enabled": False})
    assert not history._path.exists()
    history._on_event(output("out_01", "OFF"))
    assert history.summary() == {"enabled": False}


def test_a_kind_turned_off_is_neither_counted_nor_kept(history):
    history.configure({"enabled": True})
    for event in (output("out_01", "ON"), cover("salon", "opening"), click("btn", "single")):
        history._on_event(event)
    history.persist()
    history.configure({"enabled": True, "covers": False, "inputs": False})
    history._on_event(cover("salon", "closing"))
    history._on_event(click("btn", "double"))
    summary = history.summary()
    assert [e["type"] for e in summary["entities"]] == ["output"] and summary["counted"] == ["outputs"]
    history.persist()
    kept = json.loads(history._path.read_text(encoding="utf-8"))
    assert all(k.startswith("output:") for day in kept["days"].values() for k in day)
    assert list(kept["names"]) == ["output:out_01"]
    # What the file holds from before is dropped when it is read back too.
    again = UsageHistory(MagicMock(), history._path)
    history._path.write_text(json.dumps({"days": {date.today().isoformat(): {"cover:salon": {"open": {"9": 1}}}},
                                         "names": {"cover:salon": "Salon"}}), encoding="utf-8")
    again.configure({"enabled": True, "covers": False})
    assert again.summary()["entities"] == []


class _ChangedWhileWritten(dict):
    """A day an event adds to while another thread walks it."""

    def items(self):
        for pair in super().items():
            if threading.current_thread() is not threading.main_thread():
                self[f"output:late_{len(self)}"] = {}
            yield pair


async def test_the_hourly_write_survives_an_event_during_it(history):
    history.configure({"enabled": True, "days": 30})
    today = date.today().isoformat()
    history._data[today] = _ChangedWhileWritten({"output:out_01": {"on": {"8": 1}}})
    history._dirty = True

    await history._persist_off_loop()

    assert json.loads(history._path.read_text())["days"] == {today: {"output:out_01": {"on": {"8": 1}}}}
    assert history._dirty is False


async def test_a_failed_write_is_tried_again(history, monkeypatch):
    history.configure({"enabled": True, "days": 30})
    history._on_event(output("out_01", "ON"))

    def refuse(*args, **kwargs):
        raise OSError("read-only")

    monkeypatch.setattr(module, "write_atomically", refuse)
    await history._persist_off_loop()
    assert history._dirty is True


@pytest.mark.parametrize(
    ("scope", "method", "path", "allowed"),
    [
        (KeyScope.READ, "GET", "/api/usage-summary", False),
        (KeyScope.PROPOSE, "GET", "/api/usage-summary", True),
        (KeyScope.WRITE, "GET", "/api/usage-summary", True),
        # Switching the collection on is a person's decision.
        (KeyScope.WRITE, "PUT", "/api/config/usage_history", False),
        (KeyScope.PROPOSE, "POST", "/api/config/usage_history/proposals", True),
    ],
)
def test_who_reads_the_summary_and_who_switches_it_on(scope, method, path, allowed):
    assert policy.key_allows(scope, method, path) is allowed


def test_a_read_only_account_does_not_see_it():
    assert policy.required_role("GET", "/api/usage-summary").value == "admin"
