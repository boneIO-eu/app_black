"""What the problem log keeps of a warning: words of the program, never what they were filled in with."""

from __future__ import annotations

import errno
import logging

import pytest

from boneio.core.utils import problem_log
from boneio.core.utils.problem_log import ProblemLog

SECRET = "hunter2"


@pytest.fixture
def log(monkeypatch):
    """``log.recent()`` of a logger of its own; ``log.now`` moves the clock."""
    kept = ProblemLog()
    kept.now = kept.started
    monkeypatch.setattr(problem_log.time, "monotonic", lambda: kept.now)
    logger = logging.getLogger("boneio.test_problem_log")
    logger.addHandler(kept)
    logger.propagate = False
    kept.logger = logger
    kept.said = lambda **kw: kept.recent(**{"seconds": 3600, "limit": 100, **kw})[0]
    yield kept
    logger.removeHandler(kept)
    logger.propagate = True


def test_the_words_are_the_programs_and_the_values_are_not_told(log):
    log.logger.warning("Output '%s' of %d (%.2f, 0x%02X) is %d%% off: %s", SECRET, 3, 1.5, 32, 10, SECRET)
    (line,) = log.said()
    assert line["message"] == "Output '…' of … (…, 0x…) is …% off: …"
    assert line["level"] == "warning" and line["module"] == "boneio.test_problem_log" and line["count"] == 1


def test_a_text_put_together_before_it_was_logged_is_not_told(log):
    log.logger.error(f"Login with {SECRET} refused")
    log.logger.error("Login with " + SECRET.lower())
    log.logger.error("%s", SECRET)
    log.logger.error(ValueError(SECRET))
    assert SECRET not in str(log.said())
    for line in log.said():
        assert line["message"] is None and line["function"] == "test_a_text_put_together_before_it_was_logged_is_not_told"


@pytest.mark.parametrize("texts", [("code 9753", "code 9753"), ("code 9753", "code 1111")])
def test_equal_and_unequal_texts_give_the_same_answer(log, texts):
    # Otherwise a key that can have a text of its own logged could try values out.
    for text in texts:
        log.logger.warning(text)
        log.logger.warning("Refused: %s", text)
    lines = log.said()
    assert [(line["count"], line["message"]) for line in lines] == [(2, "Refused: …"), (2, None)]


def test_a_text_handed_on_by_a_helper_is_told(log):
    def warn_once(message, *args):
        log.logger.warning(message, *args)

    warn_once("No answer from %s", "device 5")
    warn_once("The port is gone")
    assert [line["message"] for line in log.said()] == ["The port is gone", "No answer from …"]


def test_the_words_are_looked_for_only_near_the_code_that_logs(log):
    def deeper(message, calls):
        if calls:
            deeper(message, calls - 1)
        else:
            log.logger.warning(message)

    deeper("a caller far away has these words", 20)
    (line,) = log.said()
    assert line["message"] is None and line["function"] == "deeper"


def test_what_kind_of_error_it_was_is_told(log):
    log.logger.error("Cannot connect to %s: %s", "10.0.0.5", ConnectionRefusedError(errno.ECONNREFUSED, SECRET))
    log.logger.error("Refused: %s", ValueError(SECRET))
    try:
        raise KeyError(SECRET)
    except KeyError:
        log.logger.exception("Polling failed")
    failed, refused, connect = log.said()
    assert connect["message"] == "Cannot connect to …: ConnectionRefusedError ECONNREFUSED"
    assert refused["message"] == "Refused: ValueError"
    assert failed["message"] == "Polling failed" and failed["exception"] == "KeyError"
    assert "exception" not in refused


def test_information_is_never_kept(log):
    log.logger.setLevel(logging.DEBUG)
    log.logger.info("%s pressed", "Bedroom")
    log.logger.debug("pressed")
    assert log.said() == []


def test_equal_lines_are_one_with_the_newest_first(log):
    for _ in range(3):
        log.logger.warning("first")
        log.now += 60
    log.logger.warning("second")
    second, first = log.said()
    assert (first["message"], first["count"], second["count"]) == ("first", 3, 1)
    assert "first" in first and first["first"] < first["last"] and "first" not in second


def test_only_the_time_and_the_number_asked_for(log):
    for text in ("a", "b", "c"):
        log.logger.warning("word %s" if text == "a" else "other %s" if text == "b" else "third %s", text)
        log.now += 100
    lines, left_out = log.recent(seconds=250, limit=1)
    assert [line["message"] for line in lines] == ["third …"] and left_out == 1


def test_a_loop_of_one_warning_does_not_push_the_others_out_and_the_log_stays_small(log):
    log.logger.warning("the one that matters")
    for _ in range(log.KEPT * 3):
        log.logger.warning("again")
    assert len(log.said()) == 2
    for number in range(log.KEPT * 2):
        exec(compile(f"log.logger.warning('line {number}')", "<many>", "exec"))  # noqa: S102 - as many places in code
    assert len(log.said(limit=10_000)) == log.KEPT


def test_a_record_that_cannot_be_read_stops_nothing(log, monkeypatch):
    monkeypatch.setattr(logging, "raiseExceptions", False)
    monkeypatch.setattr(problem_log, "_words", lambda record: 1 / 0)
    log.logger.warning("x")
    assert log.said() == []


def test_the_application_keeps_its_problems_from_the_start(monkeypatch):
    from boneio.core.utils.logger import setup_logging

    root = logging.getLogger()
    before = root.handlers[:], root.level
    monkeypatch.setattr("boneio.core.utils.logger.install_excepthooks", lambda: None)
    formatters = [handler.formatter for handler in root.handlers]
    try:
        setup_logging()
        setup_logging()
        assert root.handlers.count(problem_log.PROBLEMS) == 1
    finally:
        root.handlers[:] = before[0]
        root.setLevel(before[1])
        for handler, formatter in zip(root.handlers, formatters):
            handler.setFormatter(formatter)
