"""A restored backup keeps this controller's broker password, for the local broker only."""

from __future__ import annotations

import asyncio
import io
import tarfile
from types import SimpleNamespace

import pytest

from boneio.core.config.broker_password import current_broker_password, keep_after_restore
from boneio.webui.routes import config_backups

OLD = "host: {host}\nusername: boneio\npassword: boneio123\ntopic_prefix: boneio\n"
DEVICE = "host: localhost\nusername: boneio\npassword: !secret mqtt_password\ntopic_prefix: boneio\n"


@pytest.mark.parametrize(
    ("host", "before", "kept"),
    [
        ("localhost", "k7Qx-device", True),
        ("127.0.0.1", "k7Qx-device", True),
        ("broker.lan", "k7Qx-device", False),
        ("localhost", "boneio123", False),
        ("localhost", None, False),
    ],
)
def test_the_local_broker_keeps_the_device_password(tmp_path, host, before, kept):
    (tmp_path / "mqtt.yaml").write_text(OLD.format(host=host))
    assert keep_after_restore(str(tmp_path), before) is kept
    expected = before if kept else "boneio123"
    assert current_broker_password(str(tmp_path)) == expected
    assert ("!secret mqtt_password" in (tmp_path / "mqtt.yaml").read_text()) is kept


def test_a_restored_1_5_backup_keeps_the_password(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text("boneio:\n  name: test\nmqtt: !include mqtt.yaml\n")
    (tmp_path / "mqtt.yaml").write_text(DEVICE)
    (tmp_path / "secrets.yaml").write_text('mqtt_password: "k7Qx-device"\n')
    backups = tmp_path / "backups"
    backups.mkdir()
    backup = backups / "config_backup_v1.5.6_20250101_000000.tar.gz"
    with tarfile.open(backup, "w:gz") as tar:
        for name, text in {"config.yaml": "boneio:\n  name: old\nmqtt: !include mqtt.yaml\n",
                           "mqtt.yaml": OLD.format(host="localhost")}.items():
            info = tarfile.TarInfo(name)
            info.size = len(text.encode())
            tar.addfile(info, io.BytesIO(text.encode()))
    helper = SimpleNamespace(serial_number="s", real_serial="s")
    state = SimpleNamespace(yaml_config_file=str(tmp_path / "config.yaml"), manager=SimpleNamespace(config_helper=helper))
    monkeypatch.setattr(config_backups, "_get_app_state", lambda: state)

    result = asyncio.run(config_backups.restore_config_backup(str(backup), False, False))

    assert result["status"] == "success", result
    assert "name: old" in (tmp_path / "config.yaml").read_text()
    assert current_broker_password(str(tmp_path)) == "k7Qx-device"
