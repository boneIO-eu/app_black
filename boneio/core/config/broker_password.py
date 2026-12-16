"""The password boneIO signs in to its own broker with.

The broker's account belongs to the controller, not to the board
configuration: images draw its password per device at first boot, and only
the panel's broker page changes it. A factory reset or a restored backup
brings back mqtt.yaml as it was elsewhere, so both keep this one's password.
"""

from __future__ import annotations

import logging
import os
import re

from boneio.core.atomic_file import write_atomically
from boneio.core.config.yaml_util import load_yaml_file

_LOGGER = logging.getLogger(__name__)

_MQTT_PASSWORD_LINE = re.compile(r"^(?P<indent>\s*)password:\s*(?P<value>.*?)\s*$", re.MULTILINE)
_SECRET_REF = re.compile(r"^!secret\s+(?P<name>\S+)$")


def current_broker_password(config_dir: str) -> str | None:
    """The password boneIO signs in to its broker with, before a reset or a restore.

    Read from mqtt.yaml, following ``!secret`` into secrets.yaml. None when
    there is no mqtt.yaml, it has no password, or the secret cannot be found —
    then the reset keeps the example's value and a restore the backup's.
    """
    mqtt_path = os.path.join(config_dir, "mqtt.yaml")
    try:
        with open(mqtt_path, encoding="utf-8") as f:
            match = _MQTT_PASSWORD_LINE.search(f.read())
    except OSError:
        return None
    if not match:
        return None
    ref = _SECRET_REF.match(match.group("value"))
    if ref is None:
        import yaml

        try:
            value = yaml.safe_load(match.group("value"))
        except yaml.YAMLError:
            return None
        return str(value) if value not in (None, "") else None
    try:
        secrets = load_yaml_file(os.path.join(config_dir, "secrets.yaml")) or {}
    except Exception:  # noqa: BLE001 — an unreadable secrets.yaml is "unknown"
        return None
    found = secrets.get(ref.group("name")) if isinstance(secrets, dict) else None
    return str(found) if found is not None else None


def keep_broker_password(config_dir: str, password: str) -> None:
    """Point mqtt.yaml at secrets.yaml, holding the device's password.

    Images draw the broker's password per device at first boot. The example
    configs say "boneio123", so a reset that copied them as they are left boneIO
    unable to reach its own broker. The broker account is the device's, not
    part of the board configuration a reset restores.
    """
    mqtt_path = os.path.join(config_dir, "mqtt.yaml")
    with open(mqtt_path, encoding="utf-8") as f:
        content = f.read()
    new_content, count = _MQTT_PASSWORD_LINE.subn(
        lambda m: f"{m.group('indent')}password: !secret mqtt_password", content, count=1
    )
    if not count:
        return
    secrets_path = os.path.join(config_dir, "secrets.yaml")
    try:
        with open(secrets_path, encoding="utf-8") as f:
            secrets_text = f.read()
    except FileNotFoundError:
        secrets_text = ""
    quoted = '"' + password.replace("\\", "\\\\").replace('"', '\\"') + '"'
    line = f"mqtt_password: {quoted}"
    if re.search(r"^mqtt_password:.*$", secrets_text, re.MULTILINE):
        secrets_text = re.sub(r"^mqtt_password:.*$", lambda _m: line, secrets_text, count=1, flags=re.MULTILINE)
    else:
        secrets_text = (secrets_text.rstrip("\n") + "\n" if secrets_text.strip() else "") + line + "\n"
    write_atomically(secrets_path, secrets_text, mode=0o600)
    write_atomically(mqtt_path, new_content)
    _LOGGER.info("Kept this device's MQTT password (in secrets.yaml)")


_HOST_LINE = re.compile(r"^host:\s*[\"']?(?P<host>[^\s\"'#]+)", re.MULTILINE)
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def keep_after_restore(config_dir: str, password: str | None) -> bool:
    """Put back the broker password a restored backup replaced.

    A backup from 1.5, or from another controller, carries the password of
    the broker it was made on, which this controller's broker does not know.
    Only for the local broker: a broker of the owner's own keeps the backup's
    password, which is its own.

    Args:
        config_dir: The configuration directory, after the restore.
        password: What current_broker_password said before the restore.

    Returns:
        True if mqtt.yaml was changed.
    """
    if not password:
        return False
    try:
        with open(os.path.join(config_dir, "mqtt.yaml"), encoding="utf-8") as f:
            host = _HOST_LINE.search(f.read())
    except OSError:
        return False
    if host is None or host.group("host") not in _LOCAL_HOSTS:
        return False
    if current_broker_password(config_dir) == password:
        return False
    keep_broker_password(config_dir, password)
    return True
