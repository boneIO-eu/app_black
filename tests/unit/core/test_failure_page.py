"""The page that answers when neither the panel nor recovery can, and what may lead to it."""

from __future__ import annotations

import http.client
import re
import socket
import subprocess
import sys
import threading
import time

import pytest

from boneio.core import failure_page, recovery
from boneio.core.recovery import RecoveryReason, StartupFailures, WebSettings, describe_crash, is_damage

SECRET = "Tajne-Haslo-99"


@pytest.fixture
def web():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    yield WebSettings(port=port, expose="proxy")
    failure_page.hide()


def get(web: WebSettings, path: str = "/") -> http.client.HTTPResponse:
    connection = http.client.HTTPConnection("127.0.0.1", web.port, timeout=10)
    connection.request("GET", path)
    return connection.getresponse()


REASONS = [
    RecoveryReason(kind="config", message=SECRET, file=f"/home/boneio/{SECRET}/mqtt<b>.yaml", line=3, column=1),
    RecoveryReason(kind="config", message=SECRET),
    describe_crash(RuntimeError(SECRET)),
    describe_crash(ModuleNotFoundError(SECRET)),
    RecoveryReason(kind="hang", message=SECRET),
    RecoveryReason(kind="web", message=SECRET, error="OSError"),
    RecoveryReason(kind="web", message=SECRET, error="ImportError", damaged=True),
    RecoveryReason(kind="crash", message=SECRET),
]


@pytest.mark.parametrize("lang", ["en", "pl"])
@pytest.mark.parametrize("more", [{}, {"trying": True}, {"retry_in": 60}, {"recovery": True}])
def test_every_failure_reads_in_both_languages_and_quotes_nothing(lang, more):
    for reason in REASONS:
        failure = failure_page.Failure.of(reason, **more)
        page = failure_page.render(failure, lang)
        assert SECRET not in page and SECRET not in str(failure.to_dict()) and SECRET not in failure.state
        body = page[page.index("<body>"):page.index("<script>")]
        assert "None" not in body and "{" not in body and "<b>" not in body
        assert page.count("<h1>") == 1 and f'<html lang="{lang}"' in page
        # A board is not what a person has on the wall.
        assert "płyt" not in page and "board" not in body


def test_both_languages_have_every_text():
    assert failure_page._TEXTS["en"].keys() == failure_page._TEXTS["pl"].keys()


@pytest.mark.parametrize(
    ("accept", "lang"),
    [(None, "en"), ("", "en"), ("de-DE,de", "en"), ("pl", "pl"), ("pl-PL,pl;q=0.9,en;q=0.8", "pl"),
     ("en-US,en;q=0.9,pl;q=0.8", "en"), ("de,pl;q=0.5", "pl"), (";;,,q=", "en")],
)
def test_language(accept, lang):
    assert failure_page.language(accept) == lang


def test_the_page_changes_state_with_what_it_says_and_not_with_time():
    crash = describe_crash(RuntimeError("x"))
    waiting = failure_page.Failure.of(crash, retry_in=60)
    assert waiting.state == waiting.state
    assert waiting.state != failure_page.Failure.of(crash, trying=True).state
    assert failure_page.Failure.of(crash).state == failure_page.Failure.of(crash).state


def test_behind_the_proxy_it_is_not_on_the_network(web, monkeypatch):
    from boneio.webui import bind

    monkeypatch.setattr(bind, "docker_bridge_addresses", lambda: [])
    monkeypatch.setattr(bind, "usb_gadget_addresses", lambda: [])
    assert failure_page.show(web, REASONS[2])
    assert [server.server_address[0] for server in failure_page._servers] == ["127.0.0.1"]
    failure_page.hide()

    def missing(*_args):
        raise ImportError("psutil")

    monkeypatch.setattr(bind, "immediate_binds", missing)
    assert failure_page._addresses(web) == ["127.0.0.1"]
    assert failure_page._addresses(WebSettings(port=web.port)) == ["0.0.0.0"]


def test_a_panel_that_is_off_stays_off(web):
    web.enabled = False
    assert not failure_page.show(web, REASONS[2])
    with pytest.raises(OSError):
        get(web)


def test_a_silent_client_neither_blocks_others_nor_keeps_the_port(web):
    assert failure_page.show(web, REASONS[2])
    with socket.create_connection(("127.0.0.1", web.port)):
        response = get(web)
        assert response.status == 503
        assert response.getheader("Server") == "boneIO"
        # What is shown is changed without giving the port up.
        assert failure_page.show(web, REASONS[0])
        assert get(web).getheader(failure_page.HEADER).startswith("config")
        failure_page.hide()
        with socket.socket() as panel:
            panel.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            panel.bind(("127.0.0.1", web.port))
            panel.listen()


def test_a_taken_port_is_no_error(web):
    with socket.socket() as other:
        other.bind(("0.0.0.0", web.port))
        other.listen()
        web.expose = "all"
        assert failure_page.show(web, REASONS[2]) is False


def test_the_script_is_the_one_the_policy_allows():
    import base64
    import hashlib

    script = re.search(r"<script>(.*)</script>", failure_page.render(failure_page.Failure("web"), "en"), re.DOTALL)[1]
    assert base64.b64encode(hashlib.sha256(script.encode()).digest()).decode() in failure_page._CSP


def test_it_imports_nothing_that_may_be_the_missing_part():
    code = """
import sys
import boneio.core.failure_page
loaded = {name.split(".")[0] for name in sys.modules}
assert not loaded & {"yaml", "psutil", "fastapi", "starlette", "pydantic", "hypercorn"}, loaded
assert {n for n in sys.modules if n.startswith("boneio")} == {
    "boneio", "boneio.version", "boneio.core", "boneio.core.recovery", "boneio.core.failure_page"}
"""
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)


def test_a_start_that_works_imports_none_of_it():
    code = """
import sys
import boneio.bonecli, boneio.runner, boneio.webui.web_server
for name in ("boneio.core.failure_page", "http.server", "socketserver"):
    assert name not in sys.modules, name
"""
    subprocess.run([sys.executable, "-c", code], check=True, timeout=120)


# --- what counts as damage ---


def test_damage():
    missing_part = FileNotFoundError(2, "No such file", str(failure_page.Path(recovery.__file__).parents[1] / "x.json"))
    assert is_damage(ModuleNotFoundError("No module named 'fastapi'"))
    assert is_damage(SyntaxError("invalid syntax"))
    assert is_damage(missing_part)
    assert not is_damage(FileNotFoundError(2, "No such file", "/dev/i2c-2"))
    assert not is_damage(FileNotFoundError("nothing named"))
    assert not is_damage(ImportError("libx.so: failed to map segment: Cannot allocate memory"))
    assert not is_damage(RuntimeError("x"))


def test_damage_in_a_start_is_a_loop_at_once_and_later_it_is_a_crash(tmp_path):
    failures = StartupFailures(str(tmp_path / "config.yaml"))
    failures.record(ImportError("x"), starting=False)
    assert failures.count == 1
    failures.record(ImportError("x"))
    assert failures.in_crash_loop()
    failures.allow_one_retry()
    assert not failures.in_crash_loop()


def test_a_crash_recorded_by_an_older_version_still_reads(tmp_path):
    failures = StartupFailures(str(tmp_path / "config.yaml"))
    failures.path.write_text('{"count": 2, "last": {"kind": "crash", "message": "x: y", "failures": 2, "at": 1.0}}')
    failure = failure_page.Failure.of(failures.last_reason(), trying=True)
    assert failure.attempt == 3
    assert "None" not in failure_page.facts(failure, "en")


# --- a start that hangs ---


@pytest.fixture
def watch(web, monkeypatch):
    monkeypatch.setattr(recovery, "HANG_AFTER_SECONDS", 0.2)
    started: list[recovery.StartWatch] = []

    def start(**attributes) -> recovery.StartWatch:
        watch = recovery.StartWatch(web)
        for name, value in attributes.items():
            setattr(watch, name, value)
        started.append(watch)
        return watch

    yield start
    for one in started:
        one.finished()


def _until(condition) -> None:
    end = time.monotonic() + 30
    while not condition():
        assert time.monotonic() < end
        time.sleep(0.01)


def test_a_hang_is_told_everywhere_even_when_one_place_fails(watch, web, caplog):
    told: list[tuple] = []

    def notice(*args):
        told.append(args)
        return True

    one = watch(show_notice=notice, _log=lambda _reason: 1 / 0)
    _until(lambda: told)
    assert one.hangs
    assert get(web).getheader(failure_page.HEADER).startswith("hang")
    still_needed = told[0][2]
    assert still_needed()
    one.finished()
    assert not still_needed()


def test_migrations_are_not_a_hang(watch):
    one = watch(show_notice=lambda *_a: True)
    with one.hold():
        time.sleep(1.5)
        assert not one.hangs
    _until(lambda: one.hangs)


def test_a_finished_start_is_let_be_and_its_thread_ends(watch):
    one = watch()
    one.finished()
    _until(lambda: not any(thread.name == "start-watch" for thread in threading.enumerate()))
    assert not one.hangs


def test_no_thread_without_a_panel(monkeypatch):
    monkeypatch.setattr(recovery, "start_watch", None)
    recovery.watch_start(WebSettings(enabled=False))
    assert recovery.start_watch is None
    with recovery.not_a_hang():
        recovery.start_finished()
