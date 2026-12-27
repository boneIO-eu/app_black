"""Starting Node-RED from the panel, and what the panel is told when it does not start."""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from boneio.core import containers
from boneio.webui.routes import nodered

RUN = "2026-12-27 12:14:41,352 [INFO] RUN: docker compose -f /run/boneio-containers/93.yaml up -d node-red\n"
NO_DOCKER = "Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?"
NOT_ROOTS = (
    "/home/boneio/docker/nodered/docker-compose.yaml is missing, a symlink, or not owned by root. "
    "Reinstall it with a migration."
)


def _failed(stderr: str, rc: int = 1) -> containers.Result:
    return containers.Result(rc, "", stderr, True)


def _status(**entry: str) -> containers.Result:
    return containers.Result(0, json.dumps({"Service": "node-red", **entry}), "", True)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(nodered, "_STATUS_CACHE", {
        "state": "stopped", "problem": None, "image": "", "checked_at": -1000.0,
    })
    monkeypatch.setattr(nodered, "_update_status", {**nodered._update_status, "status": "idle"})
    app = FastAPI()
    app.include_router(nodered.router)
    return TestClient(app)


@pytest.mark.parametrize(("stderr", "reason"), [
    (f"{RUN}2026-12-27 12:14:42,001 [ERROR] rc=1: {NO_DOCKER}\n{NO_DOCKER}\n", NO_DOCKER),
    (f"2026-12-27 12:14:42,001 [ERROR] REFUSED: {NOT_ROOTS}\n", NOT_ROOTS),
    ("sudo: a password is required\n", "sudo: a password is required"),
    (RUN, ""),
])
def test_the_reason_is_the_error_once_without_the_helpers_log_format(stderr, reason):
    assert containers.reason(_failed(stderr)) == reason


def test_a_start_answers_once_the_container_is_up_and_the_next_status_is_fresh(client, monkeypatch):
    monkeypatch.setattr(containers, "start_nodered", lambda timeout: containers.Result(0, "", RUN, True))
    monkeypatch.setattr(containers, "status", lambda timeout=30: _status(State="running", Health="healthy"))
    nodered._STATUS_CACHE.update(state="running", checked_at=nodered.time.monotonic())
    assert client.post("/api/nodered/start").status_code == 204
    monkeypatch.setattr(containers, "status", lambda timeout=30: _status(State="running", Health="starting"))
    assert client.get("/api/nodered/status").json()["state"] == "starting"


@pytest.mark.parametrize(("stderr", "code"), [
    (NO_DOCKER, "daemon"), (NOT_ROOTS, "compose"), ("no space left on device", "other"), ("", "other"),
])
def test_a_failed_start_says_why(client, monkeypatch, stderr, code):
    monkeypatch.setattr(containers, "start_nodered", lambda timeout: _failed(stderr))
    answer = client.post("/api/nodered/start")
    assert answer.status_code == 502
    assert answer.json()["detail"] == {"code": code, "message": stderr or "exit code 1"}


def test_node_red_is_not_started_in_the_middle_of_its_update(client, monkeypatch):
    monkeypatch.setitem(nodered._update_status, "status", "running")
    monkeypatch.setattr(containers, "start_nodered", lambda timeout: pytest.fail("started"))
    assert client.post("/api/nodered/start").status_code == 409


@pytest.mark.parametrize(("result", "state", "running"), [
    (_status(State="running", Health="healthy"), "running", True),
    (_status(State="running"), "running", True),
    (_status(State="running", Health="starting"), "starting", True),
    (_status(State="restarting"), "restarting", False),
    (_status(State="exited"), "stopped", False),
    (containers.Result(0, "", "", True), "stopped", False),
])
def test_the_state_of_the_container(client, monkeypatch, result, state, running):
    monkeypatch.setattr(containers, "status", lambda timeout=30: result)
    answer = client.get("/api/nodered/status").json()
    assert (answer["state"], answer["running"], answer["problem"]) == (state, running, None)


def test_docker_that_does_not_answer_is_not_a_stopped_node_red(client, monkeypatch):
    # With the packaged Caddy the helper still lists Caddy.
    monkeypatch.setattr(containers, "status", lambda timeout=30: containers.Result(
        1, '{"Service": "caddy", "State": "running"}', NO_DOCKER, True))
    answer = client.get("/api/nodered/status").json()
    assert answer["state"] == "unknown"
    assert answer["problem"]["code"] == "daemon"


def test_one_status_request_asks_docker_once(client, monkeypatch):
    asked = []
    monkeypatch.setattr(containers, "status", lambda timeout=30: asked.append(1) or _status(State="restarting"))
    client.get("/api/nodered/status")
    assert asked == [1]


def test_the_log_comes_without_composes_prefix(client, monkeypatch):
    out = "\x1b[2Knode-red-1  | \n\x1b[2Knode-red-1  | Error: a | b\nnode-red-1  |     at x\n"
    monkeypatch.setattr(containers, "logs", lambda *args: containers.Result(0, out, "", True))
    assert client.get("/api/nodered/log").json() == {"log": "Error: a | b\n    at x"}


def test_a_log_that_cannot_be_read_says_why(client, monkeypatch):
    monkeypatch.setattr(containers, "logs", lambda *args: _failed(NO_DOCKER))
    assert client.get("/api/nodered/log").json()["detail"]["code"] == "daemon"
