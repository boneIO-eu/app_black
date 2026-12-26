"""Whoever opens the panel's address gets the panel, or a page saying why boneIO did not start.

Every case runs the real ``boneio run`` in a process of its own (see
tests/start_harness.py) and asks its port over HTTP.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import signal
import random
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.start_harness import ROOT, SECRET

#: A start takes 2-4 s here, and several times that while other suites run.
PATIENCE = 90

CONFIG = f"""\
boneio:
  name: test
web:
  port: {{port}}
mqtt:
  enabled: false
  host: 127.0.0.1
  password: {SECRET}
"""


def free_port() -> int:
    """Below the ports the system gives to outgoing connections: other tests make those meanwhile."""
    while True:
        with socket.socket() as s, contextlib.suppress(OSError):
            s.bind(("0.0.0.0", port := random.randint(20000, 32000)))
            return port


class Controller:
    """A directory with a configuration, and boneIO started on it."""

    def __init__(self, directory: Path) -> None:
        self.dir = directory
        self.port = free_port()
        self.config(CONFIG)
        self.process: subprocess.Popen | None = None
        self.answers: list[str] = []

    def config(self, text: str) -> None:
        (self.dir / "config.yaml").write_text(text.replace("{port}", str(self.port)))

    def start(self, fault: str = "", service: bool = True, **env: str) -> None:
        self.stop()
        environ = {k: v for k, v in os.environ.items() if k not in ("INVOCATION_ID", "BONEIO_DEV")}
        environ |= {"FAULT": fault, "PYTHONPATH": str(ROOT), "DRAWN": str(self.dir / "drawn"),
                    "https_proxy": "http://127.0.0.1:9", "http_proxy": "http://127.0.0.1:9", **env}
        if service:
            environ["INVOCATION_ID"] = "test"
        self.log = open(self.dir / "log", "ab")  # noqa: SIM115 - closed in stop()
        self.process = subprocess.Popen(
            [sys.executable, str(ROOT / "tests" / "start_harness.py"), "run", "-c", "config.yaml"],
            cwd=self.dir, env=environ, stdout=self.log, stderr=subprocess.STDOUT,
        )

    def crash(self, times: int = 1, fault: str = "crash") -> None:
        for _ in range(times):
            self.start(fault)
            assert self.process.wait(PATIENCE) == 1, self.logged()

    def stop(self) -> None:
        if self.process is None:
            return
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait()
        self.log.close()

    def logged(self) -> str:
        return (self.dir / "log").read_text(errors="replace")

    def drawn(self) -> str:
        with contextlib.suppress(FileNotFoundError):
            return (self.dir / "drawn").read_text()
        return ""

    def ask(self, path: str = "/", method: str = "GET", language: str = "en", address: str = "127.0.0.1") -> tuple[int, dict, str] | None:
        """The answer, or None while nothing answers."""
        connection = http.client.HTTPConnection(address, self.port, timeout=5)
        try:
            connection.request(method, path, headers={"Accept-Language": language})
            response = connection.getresponse()
            headers = {k.lower(): v for k, v in response.getheaders()}
            body = response.read().decode()
        except OSError:
            return None
        finally:
            connection.close()
        self.answers.append(json.dumps(headers) + body)
        return response.status, headers, body

    def wait_for(self, wanted, path: str = "/", **how) -> tuple[int, dict, str]:
        """Ask until the answer is the wanted one; what came instead, when it never is."""
        end = time.monotonic() + PATIENCE
        answer = None
        while time.monotonic() < end:
            answer = self.ask(path, **how) or answer
            if answer and wanted(*answer):
                return answer
            if self.process.poll() is not None:
                break
            time.sleep(0.05)
        raise AssertionError(f"last answer: {answer}\nexit code: {self.process.poll()}\n{self.logged()[-6000:]}")

    def wait_for_page(self, kind: str) -> tuple[int, dict, str]:
        return self.wait_for(lambda _s, headers, _b: headers.get("x-boneio-failure", "").startswith(kind))

    def wait_for_panel(self) -> dict:
        _, headers, body = self.wait_for(lambda status, _h, _b: status == 200, "/api/init")
        assert "x-boneio-failure" not in headers
        return json.loads(body)

    def wait_for_text(self, read, text: str) -> None:
        end = time.monotonic() + PATIENCE
        while text not in read():
            assert time.monotonic() < end and self.process.poll() is None, read()[-6000:]
            time.sleep(0.05)

    def failures(self) -> dict:
        path = self.dir / "startup_failures.json"
        return json.loads(path.read_text()) if path.exists() else {"count": 0}

    def with_account(self) -> None:
        from boneio.core.auth.models import Role
        from boneio.core.auth.store import UserStore

        store = UserStore.for_config_file(str(self.dir / "config.yaml"))
        store.load()
        store.add_user("pawel", "haslo-admina", Role.ADMIN)


@pytest.fixture
def controller(tmp_path):
    controller = Controller(tmp_path)
    yield controller
    controller.stop()
    # Whatever was answered to somebody who did not sign in, the text of an
    # error was not in it.
    for answer in controller.answers:
        assert SECRET not in answer
        assert "Traceback (most" not in answer


def test_a_healthy_start_gives_the_panel_and_runs_this_tree(controller):
    controller.start()
    assert controller.wait_for_panel()["needs_onboarding"] is True
    controller.process.send_signal(signal.SIGTERM)
    assert controller.process.wait(PATIENCE) == 0
    assert controller.failures()["count"] == 0


def test_broken_yaml_without_an_account_gives_the_page(controller):
    controller.config(f"boneio:\n  name: x\nweb:\n  port: {controller.port}\nmqtt:\n  password: {SECRET}\n   bad: [\n")
    controller.start()

    status, headers, body = controller.wait_for_page("config")
    assert status == 503
    assert "config.yaml:7" in body
    assert "error in the configuration" in body
    assert 'lang="en"' in body
    assert "no-store" in headers["cache-control"]
    assert "default-src 'none'" in headers["content-security-policy"]

    polish = controller.ask("/settings/outputs", language="pl-PL,pl;q=0.9,en;q=0.5")
    assert polish[0] == 503 and "błąd w konfiguracji" in polish[2] and 'lang="pl"' in polish[2]
    for method in ("POST", "PUT", "DELETE", "HEAD"):
        assert controller.ask("/api/login", method=method)[0] == 503
    api = controller.ask("/api/init")
    failure = json.loads(api[2])["failure"]
    assert failure["kind"] == "config" and failure["where"] == "config.yaml:7"
    assert 0 < failure["retry_in"] <= 60
    assert "config.yaml:7" in controller.drawn()


def test_broken_yaml_with_an_account_gives_the_sign_in_and_the_kind(controller):
    controller.with_account()
    controller.config(f"boneio:\n  name: x\nweb:\n  port: {controller.port}\n   bad: [\n")
    controller.start()

    status, _, body = controller.wait_for(lambda s, _h, _b: s == 200)
    assert "login-form" in body
    assert "config.yaml:5" in body and "error in the configuration" in body
    # A panel the browser has stored asks this one, and has to learn it as well.
    assert controller.ask("/api/init")[1]["x-boneio-failure"].startswith("config")


def test_a_crash_is_told_by_the_next_start_and_the_panel_takes_over(controller):
    controller.crash(fault="crash-once")
    assert controller.failures()["count"] == 1

    # What the next start serves until its panel is there.
    controller.start("crash-once")
    status, headers, body = controller.wait_for_page("crash")
    assert status == 503
    assert "RuntimeError" in body and "2 of 3" in body
    loading = controller.wait_for(lambda _s, _h, body: "<title>boneIO is starting…" in body)[2]
    assert "RuntimeError" in loading and "try 2 of 3" in loading
    controller.wait_for_panel()
    assert "Last error (1 of 3)" in controller.drawn() and "RuntimeError" in controller.drawn()


def test_three_crashes_without_an_account_give_the_page_and_another_try(controller):
    controller.crash(3)
    controller.start("crash")
    body = controller.wait_for_page("crash")[2]
    assert "RuntimeError" in body and "journalctl" in body
    # The start after that is a normal one again.
    assert controller.failures()["count"] == 2


def test_a_missing_module_gets_one_more_try_and_then_the_page(controller):
    fault = "import:boneio.core.manager.scheduler"
    controller.crash(1, fault)
    assert controller.failures()["count"] == 2
    controller.crash(1, fault)
    controller.start(fault)
    body = controller.wait_for_page("package")[2]
    assert "ModuleNotFoundError" in body and "pip install" in body


def test_after_a_repair_any_restart_gives_the_panel(controller):
    """As the page says: install this version again, then restart."""
    controller.with_account()
    fault = "import:boneio.core.manager.scheduler"
    controller.crash(2, fault)
    controller.start(fault)
    controller.wait_for(lambda status, _h, body: status == 200 and "login-form" in body)
    controller.process.send_signal(signal.SIGTERM)
    controller.process.wait(PATIENCE)
    controller.start()
    controller.wait_for_panel()


@pytest.mark.parametrize("fault", ["import:yaml", "syntax:boneio.core.config", "import:boneio.const"])
def test_a_module_the_start_itself_needs(controller, fault):
    controller.crash(1, fault)
    controller.start(fault)
    body = controller.wait_for_page("package")[2]
    assert ("SyntaxError" if "syntax" in fault else "ModuleNotFoundError") in body


def test_recovery_that_cannot_be_served_gives_the_page(controller):
    controller.with_account()
    controller.crash(3)
    controller.start("import:fastapi")
    body = controller.wait_for_page("crash")[2]
    assert "RuntimeError" in body


@pytest.mark.parametrize("fault", ["import:fastapi", "import:boneio.webui.app"])
def test_outputs_work_on_when_the_panel_does_not_import(controller, fault):
    controller.start(fault)
    body = controller.wait_for_page("web")[2]
    assert "ModuleNotFoundError" in body and "pip install" in body
    assert controller.process.poll() is None
    assert controller.failures()["count"] == 0
    controller.process.send_signal(signal.SIGTERM)
    assert controller.process.wait(PATIENCE) == 0


def test_a_panel_installed_again_comes_without_a_restart(controller):
    controller.start("import:fastapi", SOON="1")
    controller.wait_for_page("web")
    (controller.dir / "repaired").touch()
    controller.wait_for_panel()


def test_outputs_work_on_while_the_port_is_taken_and_the_panel_comes(controller):
    with socket.socket() as other:
        other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        other.bind(("0.0.0.0", controller.port))
        other.listen()
        controller.start("web-port")
        controller.wait_for_text(controller.logged, "The panel does not work")
        controller.wait_for_text(controller.logged, "trying it again")
        assert controller.process.poll() is None
    controller.wait_for_panel()


def test_a_web_server_that_dies_is_started_again(controller):
    controller.start("web-dies")
    controller.wait_for_panel()
    (controller.dir / "die").touch()
    status, _, body = controller.wait_for_page("web")
    assert status == 503 and "ConnectionError" in body
    (controller.dir / "serve-again").touch()
    controller.wait_for_panel()
    assert controller.failures()["count"] == 0


@pytest.mark.parametrize(("expose", "bridge"), [("all", ""), ("proxy", "up"), ("proxy", "late")])
async def test_an_open_panel_does_not_keep_a_dead_web_server_alive(controller, expose, bridge):
    import aiohttp

    web = f"  port: {{port}}\n  expose: {expose}\n  auth:\n    allow_anonymous: true\n"
    controller.config(CONFIG.replace("  port: {port}\n", web))
    controller.start("web-dies", BRIDGE=bridge)
    controller.wait_for_panel()
    addresses = ["127.0.0.1"]
    if bridge:
        (controller.dir / "bridge").touch()
        addresses.append("127.0.0.2")
        controller.wait_for(lambda status, _h, _b: status == 200, "/api/init", address=addresses[-1])
    async with aiohttp.ClientSession() as session:
        url = f"http://127.0.0.1:{controller.port}/ws/state"
        async with session.ws_connect(url) as open_panel:
            await open_panel.receive_json(timeout=PATIENCE)
            (controller.dir / "die").touch()
            for address in addresses:
                controller.wait_for(lambda _s, headers, _b: "x-boneio-failure" in headers, address=address)
            (controller.dir / "serve-again").touch()
            for address in addresses:
                controller.wait_for(lambda status, _h, _b: status == 200, "/api/init", address=address)
            # The live view works again too.
            async with session.ws_connect(url) as another:
                await another.receive_json(timeout=PATIENCE)


def test_a_start_that_hangs_says_so_and_may_still_finish(controller):
    controller.start("hang", HANG_AFTER="1")
    body = controller.wait_for_page("hang")[2]
    assert "did not finish starting" in body
    controller.wait_for_text(controller.logged, "start_harness.py")
    controller.wait_for_text(controller.drawn, "draw_recovery")
    assert controller.process.poll() is None
    (controller.dir / "let-go").touch()
    controller.wait_for_panel()


def test_an_import_that_never_ends_is_told_by_the_loading_page(controller):
    controller.start("web-hangs", HANG_AFTER="1")
    controller.wait_for(lambda _s, _h, body: "much longer than it should" in body)
    (controller.dir / "let-go").touch()
    controller.wait_for_panel()


def test_a_main_task_that_dies_is_told_and_never_takes_the_outputs_away(controller):
    controller.crash(4, "task-dies")
    failures = controller.failures()
    assert failures["count"] == 0 and failures["last"]["error"] == "ConnectionError"
    assert controller.logged().count("Manager initialization complete") == 4
    assert "RECOVERY MODE" not in controller.logged()
    assert "Last error: ConnectionError" in controller.drawn()
    controller.start()
    body = controller.wait_for_page("crash")[2]
    assert "ConnectionError" in body and "starting again" in body and " of 3" not in body
    controller.wait_for_panel()


def test_automations_that_do_not_start_leave_the_rest_running(controller):
    controller.start("automations-fail")
    controller.wait_for_panel()
    controller.wait_for_text(controller.logged, "ConnectionError")
    assert controller.process.poll() is None


def test_a_main_task_that_was_cancelled_is_none(controller):
    controller.start("task-cancelled")
    assert controller.process.wait(PATIENCE) == 0
    assert controller.failures()["count"] == 0


def test_a_hang_without_a_panel_is_told_on_the_display(controller):
    controller.config("boneio:\n  name: x\nmqtt:\n  enabled: false\n  host: 127.0.0.1\n")
    controller.start("hang", HANG_AFTER="1")
    controller.wait_for_text(controller.drawn, "Start hangs")
    assert controller.ask() is None
    (controller.dir / "let-go").touch()
    controller.wait_for_text(controller.drawn, "'Ready'")
    drawn = controller.drawn()
    assert "http" not in drawn[drawn.index("Start hangs"):]


def test_no_web_section_stays_silent(controller):
    controller.config("boneio:\n  name: x\nmqtt:\n  enabled: false\n  host: 127.0.0.1\n")
    controller.crash(3)
    controller.start("crash")
    controller.wait_for_text(controller.drawn, "draw_recovery")
    assert controller.ask() is None


def test_without_systemd_nothing_waits(controller):
    controller.crash(3)
    controller.start("crash", service=False)
    assert controller.process.wait(PATIENCE) == 1
