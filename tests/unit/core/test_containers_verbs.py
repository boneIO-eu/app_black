"""The containers helper's verb list is read once per installed helper, not per request."""

from __future__ import annotations

import json
import subprocess

import pytest

from boneio.core import containers


@pytest.fixture
def helper(tmp_path, monkeypatch):
    path = tmp_path / "boneio-containers"
    path.write_text("v1")
    monkeypatch.setattr(containers, "HELPER_PATH", str(path))
    monkeypatch.setattr(containers, "_verbs_cache", None)
    calls = []
    verbs = {"list": ["proxy-switch-state"], "rc": 0}

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, verbs["rc"], json.dumps(verbs["list"]), "")

    monkeypatch.setattr(containers.subprocess, "run", fake_run)
    return path, calls, verbs


def test_second_ask_does_not_start_the_helper(helper):
    _, calls, _ = helper
    assert containers.helper_supports("proxy-switch-state")
    assert not containers.helper_supports("proxy-switch-start")
    assert len(calls) == 1


def test_a_replaced_helper_is_asked_again(helper):
    path, calls, verbs = helper
    assert not containers.helper_supports("proxy-switch-start")
    verbs["list"] = ["proxy-switch-state", "proxy-switch-start"]
    path.write_text("v2 is longer")
    assert containers.helper_supports("proxy-switch-start")
    assert len(calls) == 2


def test_a_failed_start_is_not_remembered(helper):
    _, calls, verbs = helper
    verbs["rc"], verbs["list"] = 1, []
    assert not containers.helper_supports("proxy-switch-state")
    verbs["rc"], verbs["list"] = 0, ["proxy-switch-state"]
    assert containers.helper_supports("proxy-switch-state")
    assert len(calls) == 2


def test_no_helper_installed(helper):
    path, calls, _ = helper
    path.unlink()
    assert not containers.helper_supports("proxy-switch-state")
    assert calls == []
