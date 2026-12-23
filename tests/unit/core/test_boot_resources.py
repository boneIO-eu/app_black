"""Boot policy for the single-core controller. No real mounts or waits."""

import subprocess
from pathlib import Path

import pytest

from boneio.migrations.actions import SystemctlDaemonReload
from boneio.migrations.runner import ASSETS_DIR
from boneio.migrations.versions import v1_7_0_boot_resources as migration


@pytest.mark.parametrize(
    "operation,mounted,tree,want",
    [
        ("start", True, "/var/log", "false"),
        ("write", True, "/var/log", "true"),
        ("stop", True, "/var/log", "true"),
        ("stop", False, "/var/log", "false"),
        ("write", True, "/var/log;/other", "false"),
        ("", True, "/var/log", "false"),
    ],
)
def test_sync_direction(operation, mounted, tree, want):
    script = f"""
    mountpoint() {{ {str(mounted).lower()}; }}
    USE_RSYNC=false
    PATH_DISK="{tree}"
    {migration.LOG_SYNC}
    printf '%s' "$USE_RSYNC"
    """
    assert subprocess.check_output(["sh", "-c", script, "log2ram", operation], text=True) == want


@pytest.mark.parametrize(
    "uptime,native,pending,switch,wait",
    [
        ("55.15", True, False, "", "40"),
        ("23.03", True, False, "", "40"),
        ("87.88", True, False, '{"state": "done"}', "8"),
        ("95.03", True, False, "", ""),
        ("385.11", True, False, "", ""),
        ("bad", True, False, "", ""),
        ("55.00", False, False, "", ""),
        ("55.00", True, True, "", ""),
        ("55.00", True, False, '{"state":"running"}', ""),
    ],
)
def test_docker_delay(tmp_path: Path, uptime, native, pending, switch, wait):
    _, helper, dropin, reload_action = migration.plan()
    assert isinstance(reload_action, SystemctlDaemonReload)
    assert helper.mode == 0o755
    assert f"ExecStartPre=-{helper.dst}" in (ASSETS_DIR / dropin.src).read_text()
    if native:
        (tmp_path / "proxy-native").touch()
    if pending:
        (tmp_path / "containers-pending").touch()
    if switch:
        (tmp_path / "switch.json").write_text(switch)
    (tmp_path / "uptime").write_text(f"{uptime} 0.00\n")
    script = (ASSETS_DIR / helper.src).read_text()
    for prefix in ["/etc/boneio/", "/var/lib/boneio/proxy/", "/var/lib/boneio/", "/proc/"]:
        script = script.replace(prefix, "./")
    subprocess.run(
        ["sh", "-c", 'sleep() { printf "%s" "$1" > waited; }\n' + script],
        cwd=tmp_path, check=True, timeout=3,
    )
    result = tmp_path / "waited"
    assert (result.read_text() if result.exists() else "") == wait


@pytest.mark.parametrize("old_version", [(1, 6, 42), (1, 6, 47)])
def test_existing_install_picks_up_boot_policy_once(tmp_path, monkeypatch, old_version):
    """Cover both sides of the 1.6.43 change to log2ram's startup copy."""
    from boneio.migrations import runner
    from boneio.migrations.versions import v1_6_43_log2ram_cp as fast_copy

    monkeypatch.setattr(runner, "APPLIED_DIR", tmp_path)
    updater = runner.MigrationRunner()
    updater._discover_migrations()
    for item in updater._all_migrations:
        if item.version_tuple() <= old_version:
            (tmp_path / f"{item.version}.applied").touch()
    updater._load_applied_flags()
    steps = [item.version for item in updater._get_pending()]
    assert migration.VERSION in steps
    if old_version < (1, 6, 43):
        assert steps.index(fast_copy.VERSION) < steps.index(migration.VERSION)
    else:
        assert fast_copy.VERSION not in steps

    (tmp_path / f"{migration.VERSION}.applied").touch()
    updater._load_applied_flags()
    assert migration.VERSION not in {item.version for item in updater._get_pending()}


def test_startup_weights_do_not_change_service_order_or_restart_services():
    from configparser import ConfigParser

    from boneio.migrations.versions import v1_7_1_startup_weights as weights

    heal, runtime, reload_action = weights.plan()
    assert isinstance(reload_action, SystemctlDaemonReload)
    for action, unit, weight in [(heal, "boneio-helpers-heal", "1000"), (runtime, "containerd", "25")]:
        assert action.dst == f"/etc/systemd/system/{unit}.service.d/50-boneio-boot-priority.conf"
        assert action.mode == 0o644
        config = ConfigParser()
        config.optionxform = str
        config.read(ASSETS_DIR / action.src)
        assert config.sections() == ["Service"]
        assert dict(config["Service"]) == {"StartupCPUWeight": weight, "StartupIOWeight": weight}


def test_already_migrated_170_device_gets_weights_once(tmp_path, monkeypatch):
    from boneio.migrations import runner
    from boneio.migrations.versions import v1_7_1_startup_weights as weights

    monkeypatch.setattr(runner, "APPLIED_DIR", tmp_path)
    updater = runner.MigrationRunner()
    updater._discover_migrations()
    for item in updater._all_migrations:
        if item.version_tuple() <= (1, 7, 0):
            (tmp_path / f"{item.version}.applied").touch()
    updater._load_applied_flags()
    assert updater._get_pending()[0].version == weights.VERSION
    (tmp_path / f"{weights.VERSION}.applied").touch()
    updater._load_applied_flags()
    assert weights.VERSION not in {item.version for item in updater._get_pending()}


def test_early_io_is_optional_and_independent_of_local_mqtt():
    from configparser import ConfigParser
    from string import Template

    from boneio.migrations.versions import v1_7_2_early_io as early

    rules, helper, app, reload_action = early.plan()
    assert isinstance(reload_action, SystemctlDaemonReload)
    assert app.dst == "/etc/systemd/system/boneio.service"
    config = ConfigParser(interpolation=None)
    config.read_string(Template((ASSETS_DIR / app.src).read_text()).substitute(app.template_vars))
    assert config["Service"]["User"] == "boneio"
    assert config["Service"]["ExecStart"].startswith("/home/boneio/boneio/venv/bin/boneio run ")
    assert config["Unit"]["After"].split() == ["network.target", "boneio-oled-boot.service"]
    assert config["Unit"]["Wants"] == Path(helper.dst).name
    assert "Requires" not in config["Unit"]

    # Do not let a local broker or the one-shot device preparation delay Python.
    helper_text = (ASSETS_DIR / helper.src).read_text()
    assert "Before=boneio.service" not in helper_text
    assert "RemainAfterExit=yes" in helper_text
    assert f"ExecStart=/usr/bin/systemd-tmpfiles --create {rules.dst}" in helper_text


def test_early_io_only_changes_existing_controller_nodes():
    from boneio.migrations.versions import v1_7_2_early_io as early

    rules, helper, *_ = early.plan()
    for rule in ("80-i2c-noroot", "85-gpio-noroot"):
        assert f"ConditionPathExists=/etc/udev/rules.d/{rule}.rules" in (ASSETS_DIR / helper.src).read_text()
    lines = (ASSETS_DIR / rules.src).read_text().splitlines()
    entries = [line.split() for line in lines if line and not line.startswith("#")]
    nodes = ["i2c-2", *(f"gpiochip{i}" for i in range(4))]
    assert entries == [["z", f"/dev/{node}", "0660", "root", "gpio", "-"] for node in nodes]


def test_boot_peripherals_do_not_activate_the_link_or_buzzer():
    from boneio.migrations.versions import v1_7_3_boot_peripherals as peripherals

    driver, buzzer = peripherals.plan()
    assert driver.dst == "/etc/modules-load.d/boneio-can.conf"
    assert buzzer.dst == "/etc/tmpfiles.d/boneio-buzzer.conf"
    for action, expected in (
        (driver, "c_can_platform"),
        (buzzer, "z /sys/devices/platform/buzzer/leds/boneio:buzzer/brightness 0664 root gpio -"),
    ):
        lines = (ASSETS_DIR / action.src).read_text().splitlines()
        assert [line for line in lines if line and not line.startswith("#")] == [expected]
        assert action.on_change is None


def test_existing_install_picks_up_device_setup_in_order(tmp_path, monkeypatch):
    from boneio.migrations import runner
    from boneio.migrations.versions import v1_7_2_early_io as early
    from boneio.migrations.versions import v1_7_3_boot_peripherals as peripherals

    monkeypatch.setattr(runner, "APPLIED_DIR", tmp_path)
    updater = runner.MigrationRunner()
    updater._discover_migrations()
    for item in updater._all_migrations:
        if item.version_tuple() <= (1, 7, 1):
            (tmp_path / f"{item.version}.applied").touch()
    updater._load_applied_flags()
    for step in (early, peripherals):
        assert updater._get_pending()[0].version == step.VERSION
        (tmp_path / f"{step.VERSION}.applied").touch()
        updater._load_applied_flags()
        assert step.VERSION not in {item.version for item in updater._get_pending()}


def test_boot_priority_does_not_gate_io_or_enable_services():
    from configparser import ConfigParser

    from boneio.migrations.versions import v1_7_4_boot_priority as priority

    proxy, enumeration, reload_action = priority.plan()
    assert isinstance(reload_action, SystemctlDaemonReload)
    for install, unit, expected in (
        (proxy, "caddy", {"StartupCPUWeight": "1000", "StartupIOWeight": "1000"}),
        (enumeration, "systemd-udev-trigger", {"StartupCPUWeight": "400"}),
    ):
        assert install.dst == f"/etc/systemd/system/{unit}.service.d/50-boneio-boot-priority.conf"
        assert install.mode == 0o644 and install.on_change is None
        config = ConfigParser()
        config.optionxform = str
        config.read(ASSETS_DIR / install.src)
        assert config.sections() == ["Service"]
        assert dict(config["Service"]) == expected


def test_parallel_emmc_swap_keeps_shutdown_and_does_not_cycle_swap():
    from configparser import ConfigParser

    from boneio.migrations.versions import v1_7_9_parallel_emmc_swap as parallel

    swap, logging, reload_action = parallel.plan()
    assert isinstance(reload_action, SystemctlDaemonReload)
    assert swap.dst == "/etc/systemd/system/dev-mmcblk1p2.swap.d/50-boneio-parallel.conf"
    assert logging.dst == "/etc/systemd/system/log2ram.service.d/50-boneio-boot-priority.conf"
    # Touch neither fstab nor zram. On Debian 13 the remaining device
    # dependency is implicit and activation is requested by fstab-generator.
    for action, section, expected in (
        (swap, "Unit", {"DefaultDependencies": "no", "Conflicts": "umount.target", "Before": "umount.target"}),
        (logging, "Service", {"StartupCPUWeight": "600"}),
    ):
        assert action.on_change is None and action.mode == 0o644
        config = ConfigParser()
        config.optionxform = str
        config.read(ASSETS_DIR / action.src)
        assert config.sections() == [section]
        assert dict(config[section]) == expected


def test_parallel_emmc_swap_upgrade_from_early_caddy(tmp_path, monkeypatch):
    from boneio.migrations import runner
    from boneio.migrations.versions import v1_7_10_firstboot_mount as firstboot
    from boneio.migrations.versions import v1_7_9_parallel_emmc_swap as parallel

    monkeypatch.setattr(runner, "APPLIED_DIR", tmp_path)
    updater = runner.MigrationRunner()
    updater._discover_migrations()
    for item in updater._all_migrations:
        if item.version_tuple() <= (1, 7, 4):
            (tmp_path / f"{item.version}.applied").touch()
    updater._load_applied_flags()
    assert [m.version for m in updater._get_pending()][:2] == [parallel.VERSION, firstboot.VERSION]
    (tmp_path / f"{parallel.VERSION}.applied").touch()
    updater._load_applied_flags()
    assert parallel.VERSION not in {m.version for m in updater._get_pending()}


def test_board_waits_for_optional_fat_only_when_setup_runs():
    from configparser import ConfigParser

    from boneio.migrations.versions import v1_7_10_firstboot_mount as firstboot

    install, reload_action = firstboot.plan()
    assert install.dst == "/etc/systemd/system/boneio-board-setup.service"
    assert install.on_change is None and isinstance(reload_action, SystemctlDaemonReload)
    config = ConfigParser()
    config.read(ASSETS_DIR / install.src)
    unit, service = config["Unit"], config["Service"]
    assert unit["ConditionPathExists"] == "!/var/lib/boneio/board-setup.done"
    assert unit["Wants"] == "boot-firmware.mount"
    assert unit["After"].split() == ["local-fs.target", "systemd-modules-load.service"]
    assert "Requires" not in unit
    assert unit["Before"].split() == ["boneio-mqtt-firstboot.service", "mosquitto.service", "boneio.service"]
    # Synchronous mount request only on first boot. A FAT error must
    # still let the script fall back to probing the hardware.
    assert service["ExecStartPre"] == "-/usr/bin/systemctl --job-mode=fail start boot-firmware.mount"
    assert service["ExecStart"] == "/usr/local/sbin/boneio-board-setup"
