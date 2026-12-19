"""The HA dashboard export leaves out what the wizard's step 1 unticked."""

from __future__ import annotations

from types import SimpleNamespace

from boneio.webui.routes import dashboard, irrigation


async def test_an_unticked_irrigation_controller_is_not_exported(monkeypatch):
    monkeypatch.setattr(
        irrigation,
        "_generate_irrigation_dashboard_cards",
        lambda ctrl, serial: [{"type": "tile", "entity": f"switch.{ctrl.id}"}],
    )
    ctrl = lambda cid: SimpleNamespace(id=cid, name=cid, zones=[])  # noqa: E731
    manager = SimpleNamespace(
        config_helper=SimpleNamespace(serial_number="blk1"),
        irrigation=SimpleNamespace(controllers={"garden": ctrl("garden"), "lawn": ctrl("lawn")}),
    )

    result = await dashboard.dashboard_generate(
        manager=manager, types="irrigation", area=None, exclude_ids="lawn"
    )

    assert [s["area"] for s in result["sections"]] == ["🌿 garden"]
    assert result["summary"] == {"irrigation": 1}
