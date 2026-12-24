"""The support bundle.

The bundle leaves the building — it goes to an inbox — so the tests that
matter most are the ones about what must not be in it.
"""

from __future__ import annotations

import io
import tarfile
import time

import pytest

from boneio.core.config.secret_masking import MASK
from boneio.core.diagnostics import collect
from boneio.core.diagnostics.collect import EXCLUDED_FILES, build
from boneio.core.system import cpu_report, cpu_why
from boneio.core.system.cpu_report import CpuSnapshot, ProcessUsage


@pytest.fixture
def device(tmp_path):
    """A configured device, with credentials in the places they really live."""
    (tmp_path / "config.yaml").write_text(
        "boneio:\n  name: Kotlownia\n"
        "mqtt:\n  host: localhost\n  username: boneio\n  password: sekret-brokera\n"
        "web:\n  port: 8090\n",
        encoding="utf-8",
    )
    (tmp_path / "secrets.yaml").write_text("mqtt_pass: sekret-brokera\n", encoding="utf-8")
    (tmp_path / "users.json").write_text('{"users": [{"password_hash": "scrypt$x"}]}', encoding="utf-8")
    (tmp_path / "remote_devices.yaml").write_text(
        "- id: wled1\n  password: haslo-wled\n", encoding="utf-8"
    )
    return tmp_path


CPU_SNAPSHOT = CpuSnapshot(
    1_760_000_000.0,
    {"user": 70.0, "system": 10.0, "iowait": 0.0, "irq": 2.0, "softirq": 14.0, "idle": 4.0},
    [ProcessUsage(1, "node", "nodered.service", 81.0)],
)
CPU_WHY = {
    "threads": [{"native_id": 11, "name": "modbus-poller", "percent": 9.0}],
    "hot_thread": "modbus-poller",
    "stacks": [{"stack": "boneio/modbus/client.py:42 read", "count": 18}],
}


@pytest.fixture(autouse=True)
def _cpu(monkeypatch):
    """A real measurement takes two seconds; the bundle tests need a fixed one."""
    monkeypatch.setattr(cpu_report.SAMPLER, "measure", lambda interval=1.0: CPU_SNAPSHOT)
    monkeypatch.setattr(cpu_why, "explain", lambda interval=1.0: CPU_WHY)


def members(payload: bytes) -> dict[str, str]:
    """Read the archive back as {path inside the bundle: text}."""
    out = {}
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
        for info in archive.getmembers():
            handle = archive.extractfile(info)
            body = handle.read().decode("utf-8") if handle else ""
            out[info.name.split("/", 1)[1]] = body
    return out


def config_of(device):
    from boneio.core.config.yaml_util import load_yaml_file

    return load_yaml_file(str(device / "config.yaml"))


# --------------------------------------------------------- what must not leak


def test_no_configured_secret_survives_anywhere(device):
    """Every file is scrubbed, not just the ones someone remembered."""
    payload, _ = build(config_of(device), device / "config.yaml")
    for path, body in members(payload).items():
        assert "sekret-brokera" not in body, f"broker password leaked into {path}"


def test_the_credential_files_are_never_read(device):
    payload, _ = build(config_of(device), device / "config.yaml")
    files = members(payload)

    for name in EXCLUDED_FILES:
        assert f"config/{name}" not in files
    assert "scrypt$x" not in "".join(files.values())
    # The omission is recorded, so nobody wonders whether it was forgotten.
    assert "config/secrets.yaml.omitted" in files


def test_no_json_in_the_config_directory_is_collected(device):
    """The keys of paired controllers, and any other JSON, stay on the device."""
    (device / "controllers.json").write_text('{"controllers": [{"key": {"secret": "klucz-pary"}}]}', encoding="utf-8")
    (device / "other.json").write_text('{"x": "inny-sekret"}', encoding="utf-8")
    payload, _ = build(config_of(device), device / "config.yaml")
    everything = "".join(members(payload).values())
    assert "klucz-pary" not in everything
    assert "inny-sekret" not in everything


def test_secrets_from_included_files_are_scrubbed_too(device):
    """remote_devices.yaml holds device passwords; it is still collected."""
    payload, _ = build(config_of(device), device / "config.yaml")
    files = members(payload)
    assert "config/remote_devices.yaml" in files
    assert "haslo-wled" not in files["config/remote_devices.yaml"]


def test_the_readme_says_what_was_removed(device):
    payload, _ = build(config_of(device), device / "config.yaml")
    readme = members(payload)["README.txt"]
    assert "secret value(s)" in readme
    assert "secrets.yaml" in readme
    # And warns about what it still contains.
    assert "public forum" in readme


# ------------------------------------------------------------ what is in it


def test_the_bundle_holds_the_sections_support_asks_for(device):
    payload, name = build(config_of(device), device / "config.yaml")
    files = members(payload)

    assert name.endswith(".tar.gz")
    assert "Kotlownia" in name  # findable in an inbox
    for expected in (
        "README.txt",
        "summary.txt",
        "config/config.yaml",
        "logs/boneio.log",
        "status/mqtt.txt",
        "status/mosquitto.txt",
        "status/docker.txt",
        "status/system.txt",
        "status/network.txt",
    ):
        assert expected in files, f"{expected} missing"


def test_the_summary_says_how_much_is_configured(device):
    payload, _ = build(config_of(device), device / "config.yaml")
    summary = members(payload)["summary.txt"]
    assert "Kotlownia" in summary
    assert "localhost" in summary
    # The username is not a secret and support needs it to match broker logs.
    assert "boneio" in summary


def test_the_summary_names_the_unit(device):
    """A bundle detached from whoever sent it still says which device it is."""
    payload, _ = build(config_of(device), device / "config.yaml", serial="blk265f49")
    summary = members(payload)["summary.txt"]
    assert "blk265f49" in summary


def test_an_overridden_serial_reports_the_real_one_too(device):
    """Support needs to know the unit answers to a serial it was not born with."""
    payload, _ = build(
        config_of(device),
        device / "config.yaml",
        serial="blk000000",
        real_serial="blk265f49",
    )
    summary = members(payload)["summary.txt"]
    assert "blk000000" in summary
    assert "blk265f49" in summary


def test_an_unknown_serial_is_said_rather_than_left_blank(device):
    payload, _ = build(config_of(device), device / "config.yaml")
    assert "(unknown)" in members(payload)["summary.txt"]


def test_a_local_broker_is_reported_on(device):
    payload, _ = build(config_of(device), device / "config.yaml")
    assert "systemctl status mosquitto" in members(payload)["status/mosquitto.txt"]


def test_a_remote_broker_is_not_looked_for_locally(tmp_path):
    """systemctl here would say nothing about someone else's broker."""
    (tmp_path / "config.yaml").write_text(
        "mqtt:\n  host: 192.168.1.50\n  password: x\n", encoding="utf-8"
    )
    from boneio.core.config.yaml_util import load_yaml_file

    payload, _ = build(load_yaml_file(str(tmp_path / "config.yaml")), tmp_path / "config.yaml")
    body = members(payload)["status/mosquitto.txt"]
    assert "192.168.1.50" in body
    assert "not on this device" in body


# ------------------------------------------------------- when things are bad


def test_a_missing_command_does_not_break_the_bundle(device, monkeypatch):
    """A bundle that fails because one tool is absent is a bundle nobody gets."""
    monkeypatch.setattr("boneio.core.diagnostics.collect.shutil.which", lambda _: None)
    # Docker is reached through boneio-containers first, so a device that has
    # the helper installed (the dev controller does) would still report it.
    monkeypatch.setattr(
        "boneio.core.diagnostics.collect.containers.helper_available",
        lambda recheck=False: False,
    )
    payload, _ = build(config_of(device), device / "config.yaml")
    assert "is not installed" in members(payload)["status/docker.txt"]


def test_an_empty_config_still_produces_a_bundle(tmp_path):
    """A config that will not parse is often the fault being reported."""
    (tmp_path / "config.yaml").write_text("", encoding="utf-8")
    payload, _ = build({}, tmp_path / "config.yaml")
    assert "summary.txt" in members(payload)


def test_an_unreadable_config_file_becomes_a_note_not_a_crash(device, monkeypatch):
    def boom(*_args, **_kwargs):
        raise OSError("permission denied")

    monkeypatch.setattr("pathlib.Path.read_text", boom)
    payload, _ = build(config_of(device), device / "config.yaml")
    assert "could not read" in members(payload)["config/config.yaml"]


def test_the_capture_window_is_stated_either_way(device):
    with_capture, _ = build(config_of(device), device / "config.yaml", capture_started=1_700_000_000)
    assert "DEBUG CAPTURE" in members(with_capture)["summary.txt"]

    without, _ = build(config_of(device), device / "config.yaml")
    summary = members(without)["summary.txt"]
    assert "no debug capture" in summary
    # And says what to do about it, since that is the common case.
    assert "reproduce" in summary


def test_archive_entries_are_not_world_readable(device):
    payload, _ = build(config_of(device), device / "config.yaml")
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
        assert all(info.mode == 0o600 for info in archive.getmembers())


def test_a_yaml_file_nothing_includes_is_still_scrubbed(tmp_path):
    """The leak this module had before the test above caught it.

    collect_secrets only sees what config.yaml pulls in. A file left in the
    directory — from an edit, or included conditionally — would have gone out
    with its passwords intact.
    """
    (tmp_path / "config.yaml").write_text("mqtt:\n  password: main-secret\n", encoding="utf-8")
    (tmp_path / "orphan.yaml").write_text(
        "- id: wled1\n  password: orphan-secret\n", encoding="utf-8"
    )
    from boneio.core.config.yaml_util import load_yaml_file

    payload, _ = build(load_yaml_file(str(tmp_path / "config.yaml")), tmp_path / "config.yaml")
    body = members(payload)["config/orphan.yaml"]
    assert "orphan-secret" not in body
    assert MASK in body


ESPHOME_KEY = "c2VrcmV0LWtsdWN6LWVzcGhvbWUtMzItYmFqdHk="


def test_encryption_keys_and_alarm_codes_are_masked_by_key(tmp_path):
    """Values only an administrator reads are masked where they stand in the files.

    By key, not as text: a four-digit code scrubbed everywhere it appears
    would mangle every timestamp and address in the log.
    """
    (tmp_path / "config.yaml").write_text("boneio:\n  name: Dom\n", encoding="utf-8")
    (tmp_path / "secrets.yaml").write_text("esp2_key: tajny-klucz-z-sekretow\n", encoding="utf-8")
    (tmp_path / "devices.yaml").write_text(
        "alarm:\n"
        "  - id: house\n"
        '    code: "1234"\n'
        "  - code: '5678'  # garage\n"
        "    name: Garage\n"
        "  - Code: 4321\n"
        "remote_devices:\n"
        "  - id: esp1\n"
        "    esphome_api:\n"
        f'      encryption_key: "{ESPHOME_KEY}"\n'
        "  - id: esp2\n"
        "    esphome_api:\n"
        "      encryption_key: !secret esp2_key\n"
        "address:\n"
        '  postcode: "60-123"\n'
        "  code_length: 4\n"
        '  zip_code: "99"\n'
        "  barcode: 1234\n",
        encoding="utf-8",
    )
    from boneio.core.config.yaml_util import load_yaml_file
    from boneio.core.diagnostics.collect import gather_secrets

    config = load_yaml_file(str(tmp_path / "config.yaml"))
    body = members(build(config, tmp_path / "config.yaml")[0])["config/devices.yaml"]

    assert ESPHOME_KEY not in body
    assert "5678" not in body and "4321" not in body
    assert f'    code: {MASK}\n' in body
    assert f"  - code: {MASK}\n" in body
    assert f"      encryption_key: {MASK}\n" in body
    # A reference names the secret, it does not hold it.
    assert "      encryption_key: !secret esp2_key\n" in body
    # Keys that merely contain the word are left as they are.
    assert '  postcode: "60-123"\n' in body
    assert "  code_length: 4\n" in body
    assert '  zip_code: "99"\n' in body
    assert "  barcode: 1234\n" in body
    # Not added to the text scrub, which would replace "1234" everywhere.
    assert "1234" not in gather_secrets(config, tmp_path)


def test_an_alarm_code_inside_an_mqtt_message_is_masked(tmp_path):
    """An mqtt action that arms an alarm panel carries the user code in its JSON message."""
    (tmp_path / "config.yaml").write_text(
        "boneio:\n  name: Dom\n"
        "remote_inputs:\n"
        "  - id: arm\n"
        "    actions:\n"
        "      single:\n"
        "        - action: mqtt\n"
        "          topic: n64/c9/cmd/part/1\n"
        """          action_mqtt_msg: '{"action":"ARM_AWAY","code":"2580"}'\n"""
        "        - action: mqtt\n"
        "          topic: n64/c9/cmd/part/1\n"
        """          action_mqtt_msg: "{\\"action\\": \\"DISARM\\", \\"code\\": 1470}"\n"""
        """          note: '{"barcode":"9999","code_length":4}'\n""",
        encoding="utf-8",
    )
    from boneio.core.config.yaml_util import load_yaml_file

    config = load_yaml_file(str(tmp_path / "config.yaml"))
    body = members(build(config, tmp_path / "config.yaml")[0])["config/config.yaml"]

    assert "2580" not in body and "1470" not in body
    assert '"action":"ARM_AWAY"' in body
    assert '"barcode":"9999","code_length":4' in body


def test_a_file_that_will_not_parse_is_shipped_but_not_trusted(tmp_path, caplog):
    """It still goes in — broken YAML is often the fault — with a warning."""
    (tmp_path / "config.yaml").write_text("mqtt:\n  password: main-secret\n", encoding="utf-8")
    (tmp_path / "broken.yaml").write_text("this: [is: not: valid\n", encoding="utf-8")
    from boneio.core.config.yaml_util import load_yaml_file

    payload, _ = build(load_yaml_file(str(tmp_path / "config.yaml")), tmp_path / "config.yaml")
    assert "config/broken.yaml" in members(payload)


# ------------------------------------------------------------------------ cpu


def test_the_bundle_says_what_uses_the_cpu(device):
    payload, _ = build(config_of(device), device / "config.yaml", cpu_tasks={"Poller.run": 4})
    cpu = members(payload)["status/cpu.txt"]
    assert "nodered.service" in cpu
    assert "softirq" in cpu
    assert "modbus-poller" in cpu
    assert "boneio/modbus/client.py:42 read" in cpu
    assert "Poller.run" in cpu


def test_a_cpu_that_cannot_be_measured_is_a_note_not_a_crash(device, monkeypatch):
    def broken(interval=1.0):
        raise RuntimeError("no /proc")

    monkeypatch.setattr(cpu_report.SAMPLER, "measure", broken)
    payload, _ = build(config_of(device), device / "config.yaml")
    assert "[could not measure the CPU: no /proc]" in members(payload)["status/cpu.txt"]


# --------------------------------------------- files that cannot be loaded

BROKEN_BROKER = {
    "refused include": "host: localhost\npassword: Sekret-123\nextra: !include users.json\n",
    "broken indentation": "host: localhost\n  password: Sekret-123\n port: 1883\n",
    "no tags help": "host: [localhost\npassword: 'Sekret-123'  # the broker's\n",
    "flow mapping": "{host: localhost, password: Sekret-123\n",
    "block value": "password: |\n  Sekret-123\nhost: [\n",
    "value on the next line": "password:\n    Sekret-123\nhost: [\n",
    "no space": "host: [\npassword:Sekret-123\n",
}


@pytest.mark.parametrize("broken", BROKEN_BROKER.values(), ids=BROKEN_BROKER)
def test_a_file_that_does_not_load_shows_no_password(device, monkeypatch, broken):
    (device / "mqtt.yaml").write_text(broken, encoding="utf-8")
    (device / "other.yaml").write_text("- topic: Sekret-123\n", encoding="utf-8")
    monkeypatch.setattr(collect, "_run", lambda command, **kwargs: "journal: Sekret-123 refused")

    payload, _ = build({}, device / "config.yaml")
    files = members(payload)

    for path, body in files.items():
        assert "Sekret-123" not in body, f"password leaked into {path}"
    # The file is there, with the lines the owner needs to see.
    assert "password" in files["config/mqtt.yaml"]
    for line in broken.splitlines():
        if "Sekret" not in line:
            assert line in files["config/mqtt.yaml"]


def test_a_reference_in_a_broken_file_is_not_taken_for_a_password(device):
    (device / "mqtt.yaml").write_text(
        "password: !secret mqtt_pass\ntoken: !include users.json\nhost: [\n", encoding="utf-8"
    )
    (device / "other.yaml").write_text("- id: users.json\n  x: mqtt_pass\n", encoding="utf-8")

    files = members(build({}, device / "config.yaml")[0])

    assert files["config/mqtt.yaml"].startswith("password: !secret mqtt_pass\ntoken: !include users.json\n")
    assert files["config/other.yaml"] == "- id: users.json\n  x: mqtt_pass\n"


#: A broken file, and the password another file may repeat.
ELSEWHERE = {
    "flow mapping": ("{password: Sekret-123, host: y\n", "Sekret-123"),
    "flow list": ("password: [abcd, Sekret-123]\nhost: [\n", "Sekret-123"),
    "flow list over lines": ("password: [abcd,\n  Sekret-123]\nhost: [\n", "Sekret-123"),
    "indented list": ("password:\n  - Sekret-123\nhost: [\n", "Sekret-123"),
    "list at the key's column": ("password:\n- Sekret-123\nhost: [\n", "Sekret-123"),
    "escaped quote": ('password: "Sek\\"ret-123"\nhost: [\n', 'Sek"ret-123'),
    "doubled quote": ("password: 'Sek''ret-123'\nhost: [\n", "Sek'ret-123"),
    "comma in a block value": ("password: abcd,Sekret-123\nhost: [\n", "abcd,Sekret-123"),
    "after an alarm code": ("{code: 1234, password: Sekret-123\n", "Sekret-123"),
    "after a reference": ("{password: !secret p, token: Sekret-123\n", "Sekret-123"),
    "open list, two on a line": ("password: [\n  abcd, Sekret-123]\nhost: [\n", "Sekret-123"),
    "flow mapping over lines": ("{password:\n  Sekret-123, host: y\n", "Sekret-123"),
}


@pytest.mark.parametrize(("broken", "password"), ELSEWHERE.values(), ids=ELSEWHERE)
def test_a_broken_file_password_is_removed_from_the_other_files(device, monkeypatch, broken, password):
    (device / "mqtt.yaml").write_text(broken, encoding="utf-8")
    (device / "other.yaml").write_text(f"- topic: {password}\n", encoding="utf-8")
    monkeypatch.setattr(collect, "_run", lambda command, **kwargs: f"journal: {password} refused")

    for path, body in members(build({}, device / "config.yaml")[0]).items():
        assert password not in body, f"password leaked into {path}"
        assert "Sekret-123" not in body, f"password leaked into {path}"


def test_a_list_after_a_value_is_not_part_of_it():
    text = "password: abcd\n- id: kitchen\n"
    assert collect._mask_by_line(text)[0].endswith("- id: kitchen\n")


def test_an_unterminated_quote_full_of_backslashes_ends_at_once():
    started = time.monotonic()
    collect._mask_by_line('password: "' + "\\" * 2000)
    assert time.monotonic() - started < 1


@pytest.mark.parametrize("line", ["code: 1234  # the password:", "{code: 1234, password:"])
def test_a_key_with_nothing_after_it_leaves_the_line_masked(line):
    assert "1234" not in collect._mask_by_line(f"{line}\n  abcd\n")[0]


def test_an_unterminated_quote_holds_the_lines_after_it_whatever_follows_it():
    masked = collect._mask_by_line('password: "abc token: d\n  host: Sekret-123"\n')[0]
    assert "Sekret-123" not in masked
