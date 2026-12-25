"""A change that is stored and not applied is said to be just that, with the reason, and without a secret for readers."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from boneio.core.auth.api_keys import KeyScope
from boneio.core.auth.models import Role
from boneio.exceptions import HIDDEN, NEEDS_RESTART, Reason, joined, reason_of
from boneio.webui.routes import config_core
from boneio.webui.routes import proposals as proposal_routes
from tests.unit.webui.test_mcp import OUTPUTS, _call, _key, _text
from tests.unit.webui.test_mcp import device  # noqa: F401 - a fixture
from tests.unit.webui.test_remote_import_ropam import FILE

ADMIN = SimpleNamespace(state=SimpleNamespace(role=Role.ADMIN, api_key=None))
VIEWER = SimpleNamespace(state=SimpleNamespace(role=Role.VIEWER, api_key=None))
WRONG = {"section": "output", "error": Reason("output 'far': its expander is not available")}
ERROR = {"status": "error", "reloaded_sections": [], "failed_sections": [WRONG]}
@pytest.fixture
def reload(device):  # noqa: F811
    """Sets what the manager's reload answers."""
    def answer(result):
        mock = device.state.manager.reload_config
        mock.side_effect = result if isinstance(result, Exception) else None
        mock.return_value = result
    return answer


@pytest.fixture
def panel(device):  # noqa: F811
    """The reload route asked by an administrator, a viewer or a key."""
    app = FastAPI()
    app.include_router(config_core.router)
    app.add_exception_handler(config_core.ReasonError, config_core.tell_reason)
    asks = {}

    @app.middleware("http")
    async def who(request, call_next):
        request.state.role, request.state.api_key = asks["role"], asks.get("key")
        return await call_next(request)

    def ask(role, key=None):
        asks.update(role=role, key=key)
        return TestClient(app).post("/api/config/reload", json=["output"])
    return ask


def _failing(error: str, status: str = "error") -> dict:
    return {"status": status, "reloaded_sections": [], "failed_sections": [{"section": "output", "error": error}]}


# ── POST /config/reload ──────────────────────────────────────────────────


def test_a_failed_reload_names_the_section_and_why(panel, reload):
    reload(ERROR)
    answer = panel(Role.ADMIN)
    assert answer.status_code == 500
    assert answer.json()["detail"] == "Reload: output: output 'far': its expander is not available"


def test_a_partial_reload_is_answered_with_what_failed(panel, reload):
    reload({**ERROR, "status": "partial"})
    answer = panel(Role.ADMIN)
    assert answer.status_code == 200 and answer.json()["failed_sections"] == [WRONG]


@pytest.mark.parametrize("status", ["error", "partial"])
@pytest.mark.parametrize("text", ["login with hunter22 refused", "code 975", "nothing secret at all"])
def test_a_reader_is_told_the_same_whatever_a_foreign_error_holds(panel, reload, device, status, text):  # noqa: F811
    config_core._config_cache["data"].update({
        "mqtt": {"password": "hunter22"}, "template": [{"id": "alarm", "codes": [{"name": "a", "code": 975}]}]})
    reload(_failing(joined([reason_of(ValueError(text))], "output 'a'"), status))
    assert text in panel(Role.ADMIN).text
    for reader in (panel(Role.VIEWER), panel(Role.VIEWER, SimpleNamespace(name="agent"))):
        assert text not in reader.text and f"output 'a': {HIDDEN}" in reader.text


def test_a_text_without_its_version_for_readers_is_hidden_from_them(panel, reload):
    reload(_failing("login with hunter22 refused"))
    assert panel(Role.VIEWER).json()["detail"] == f"Reload: output: {HIDDEN}"


def test_a_reload_that_breaks_off_shows_a_reader_no_text_of_the_error(panel, reload):
    reload(RuntimeError("login with hunter22 refused"))
    assert "hunter22" in panel(Role.ADMIN).json()["detail"]
    viewer = panel(Role.VIEWER)
    assert viewer.status_code == 500 and viewer.json()["detail"] == f"Error reloading config: {HIDDEN}"


def test_a_failed_reload_names_what_it_put_right_beside(panel, reload):
    assert "cleared_sections" not in (reload(ERROR) or panel(Role.ADMIN)).json()
    reload({**ERROR, "cleared_sections": ["cover_group"]})
    for role in (Role.ADMIN, Role.VIEWER):
        assert panel(role).json()["cleared_sections"] == ["cover_group"]


# ── what was stored before ───────────────────────────────────────────────


@pytest.mark.parametrize("failed", [[], [WRONG]])
async def test_an_answer_to_a_save_names_what_its_reload_put_right_beside(device, reload, failed):  # noqa: F811
    reload({"status": "partial" if failed else "success", "failed_sections": failed, "cleared_sections": ["cover_group"]})
    said = await config_core.apply_saved("output", {}, ADMIN)
    assert said["applied"] is not bool(failed) and said["cleared_sections"] == ["cover_group"]


async def test_reload_after_save_never_raises_and_says_what_is_not_applied(device, reload):  # noqa: F811
    reload({"status": "success", "reloaded_sections": ["output"], "failed_sections": []})
    assert await config_core.reload_after_save(["output"]) == []
    for status in ("error", "partial"):
        reload({**ERROR, "status": status})
        assert await config_core.reload_after_save(["output"]) == [WRONG]
    reload(RuntimeError("bus gone"))
    assert await config_core.reload_after_save(["output", "cover"]) == [
        {"section": "output", "error": HIDDEN}, {"section": "cover", "error": HIDDEN}]
    assert {f["error"] for f in await config_core.reload_after_save(["output", "cover"], ADMIN)} == {"bus gone"}


async def test_files_that_do_not_load_are_not_taken_for_applied(device, reload):  # noqa: F811
    reload({"status": "error", "message": "config.yaml, line 9", "reason": "config.yaml, line 9: !!hunter2",
            "reloaded_sections": [], "failed_sections": []})
    assert await config_core.reload_after_save(["output"]) == [{"section": "output", "error": "config.yaml, line 9"}]
    assert await config_core.reload_after_save(["output"], VIEWER) == [{"section": "output", "error": "config.yaml, line 9"}]
    (told,) = await config_core.reload_after_save(["output"], ADMIN)
    assert "hunter2" in told["error"]


async def test_reload_after_save_shows_a_foreign_error_only_to_a_known_administrator(device, reload):  # noqa: F811
    reload(_failing(reason_of(ValueError("login with hunter22 refused"))))
    assert "hunter22" in (await config_core.reload_after_save(["output"], ADMIN))[0]["error"]
    for request in (None, VIEWER):
        assert await config_core.reload_after_save(["output"], request) == [{"section": "output", "error": HIDDEN}]


@pytest.mark.parametrize("status", ["error", "partial"])
def test_a_key_is_told_that_its_save_is_stored_and_not_applied(device, reload, status):  # noqa: F811
    reload({**ERROR, "status": status})
    reply = _call(device, _key(device, KeyScope.WRITE), "boneio_save", section="output", data=OUTPUTS)
    text = _text(reply)
    assert reply["result"]["isError"] is False
    assert '"applied":false' in text and "its expander is not available" in text
    assert "Saved, not applied: output 'far': " in text and "put back" in text
    assert "OUT 01" in device.config_file.read_text(encoding="utf-8")


@pytest.mark.parametrize(("entries", "says", "not_says"), [
    ([WRONG], ["correct the entry named"], ["restarts the controller", "not part of what you saved"]),
    ([{"section": "cover_group", "error": Reason("cover group 'g': no")}],
     ["cover group 'g': no (section cover_group)", "'cover_group' is not part of what you saved"],
     ["correct the entry named", "restarts the controller"]),
    # A reload of the outputs builds the groups too: the entry leads to its section, the section to a wrong one.
    ([{"section": "output", "error": Reason("output group 'g': output 'x' not found")}],
     ["Saved, not applied: output group 'g': output 'x' not found (section output or output_group)",
      "correct the entry named, in the section it is in"], ["not part of what you saved"]),
    ([{"section": "event", "error": Reason("binary_sensor 'b': no pin")}],
     ["binary_sensor 'b': no pin (section event or binary_sensor)"], []),
    ([{"section": "output", "error": NEEDS_RESTART}], ["restarts the controller"], ["correct the entry named"]),
    ([WRONG, {"section": "cover_group", "error": Reason("cover group 'g': no")}],
     ["correct the entry named", "'cover_group' is not part"], ["restarts the controller"]),
])
def test_the_advice_goes_with_the_cause(device, reload, entries, says, not_says):  # noqa: F811
    reload({"status": "error", "reloaded_sections": [], "failed_sections": entries})
    text = _text(_call(device, _key(device, KeyScope.WRITE), "boneio_save", section="output", data=OUTPUTS))
    for words in says:
        assert words in text
    for words in not_says:
        assert words not in text


def test_a_key_is_told_that_its_save_is_applied(device):  # noqa: F811
    text = _text(_call(device, _key(device, KeyScope.WRITE), "boneio_save", section="output", data=OUTPUTS))
    assert '"applied":true' in text and "not_applied" not in text


def test_an_import_that_is_not_applied_is_saved(device, reload):  # noqa: F811
    reload({"status": "partial", "reloaded_sections": ["remote_inputs"],
            "failed_sections": [{"section": "remote_devices", "error": Reason("remote device 'x': no")}]})
    text = _text(_call(device, _key(device, KeyScope.WRITE), "boneio_import_ropam", content=FILE))
    assert '"saved":true' in text and '"applied":false' in text and "Saved, not applied: " in text


@pytest.mark.parametrize("status", ["error", "partial"])
async def test_an_approved_proposal_that_is_not_applied_is_stored_and_out_of_the_queue(device, reload, status):  # noqa: F811
    made = await proposal_routes.propose_section(
        "output", proposal_routes.NewProposal(data=OUTPUTS, rationale=""), ADMIN)
    reload({**ERROR, "status": status})
    answer = await proposal_routes.approve_proposal(made["proposal"]["id"], ADMIN, None)
    assert answer["applied"] is False and answer["not_applied"] == [WRONG]
    assert "OUT 01" in device.config_file.read_text(encoding="utf-8")
    assert (await proposal_routes.list_proposals())["proposals"] == []


async def test_a_section_that_waits_for_a_restart_is_not_applied(device):  # noqa: F811
    made = await proposal_routes.propose_section(
        "modbus", proposal_routes.NewProposal(data=[{"id": "rs485", "port": "uart1"}], rationale=""), ADMIN)
    answer = await proposal_routes.approve_proposal(made["proposal"]["id"], ADMIN, None)
    assert answer["restart_required"] is True and answer["applied"] is False
    assert answer["not_applied"] == [{"section": "modbus", "error": NEEDS_RESTART}]
    device.state.manager.reload_config.assert_not_awaited()


async def test_a_restart_section_put_back_as_it_runs_is_applied_without_a_reload(device, monkeypatch):  # noqa: F811
    made = await proposal_routes.propose_section(
        "modbus", proposal_routes.NewProposal(data=[{"id": "rs485", "port": "uart1"}], rationale=""), ADMIN)
    device.state.manager.config_helper.back_as_running.return_value = True
    answer = await proposal_routes.approve_proposal(made["proposal"]["id"], ADMIN, None)
    assert answer["applied"] is True and "restart_required" not in answer
    device.state.manager.reload_config.assert_not_awaited()


async def test_a_refused_save_still_is_an_error(device):  # noqa: F811
    with pytest.raises(HTTPException):
        await config_core.append_section_entries("output", [])
