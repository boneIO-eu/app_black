"""Bonecli script."""

from __future__ import annotations

import time as _boot_time

_BOOT_T0 = _boot_time.monotonic()

import logging
import os

os.environ["W1THERMSENSOR_NO_KERNEL_MODULE"] = "1"

import argparse
import asyncio
import contextlib
import sys

print(f"[BOOT TIMING] stdlib imports: {_boot_time.monotonic() - _BOOT_T0:.2f}s", flush=True)

# All boneio imports are lazy (inside run/run_modbus_command) to minimize
# startup time. Only version is imported here for --version CLI flag.
_t_ver = _boot_time.monotonic()
from boneio.version import __version__

print(f"[BOOT TIMING] ALL imports: {_boot_time.monotonic() - _BOOT_T0:.2f}s", flush=True)

TASK_CANCELATION_TIMEOUT = 1

_LOGGER = logging.getLogger(__name__)


def _port_arg(value: str) -> str:
    """Accept a UART key or a USB adapter path; reject anything else."""
    from boneio.const import UARTS
    from boneio.core.config.modbus_buses import is_valid_port

    if is_valid_port(value):
        return value
    raise argparse.ArgumentTypeError(
        f"{value!r} is not a UART ({', '.join(UARTS)}) or a USB adapter path"
    )


def get_arguments() -> argparse.Namespace:
    """Get parsed passed in arguments."""
    from boneio.const import ACTION

    parser = argparse.ArgumentParser(
        description="boneIO app for BeagleBone Black.",
    )
    subparsers = parser.add_subparsers(dest=ACTION, required=True)

    # The service always runs "boneio run". Other commands and top-level
    # help still get the complete parser, including real Modbus choices.
    run_only = sys.argv[1:2] == ["run"]
    if not run_only:
        from boneio.core.auth.cli import add_accounts_parser

        add_accounts_parser(subparsers)

    run_parser = subparsers.add_parser("run")
    run_parser.add_argument(
        "--debug",
        "-d",
        action="count",
        help="Start boneIO in debug mode",
        default=0,
    )
    run_parser.add_argument(
        "-c",
        "--config",
        metavar="path_to_config_dir",
        default="./config.yaml",
        help="File which contains boneIO configuration",
    )
    run_parser.add_argument(
        "--mqttusername",
        help="Mqtt username to use if you don't want provide in file.",
    )
    run_parser.add_argument(
        "--mqttpassword",
        help="Mqtt password to use if you don't want provide in file.",
    )
    if run_only:
        return parser.parse_args()

    modbus_parser = subparsers.add_parser("modbus")
    modbus_parser.add_argument(
        "--debug",
        "-d",
        action="count",
        help="Start boneIO in debug mode",
        default=0,
    )
    modbus_parser.add_argument(
        "--port",
        "--uart",
        dest="port",
        type=_port_arg,
        help="UART name (uart1, uart4) or USB adapter path (/dev/ttyUSB0, /dev/serial/by-id/...)",
        required=True,
    )
    modbus_parser.add_argument(
        "--address",
        type=lambda x: int(x, 0),
        required=False,
        default=1,
        help="Current device address (hex or integer)",
    )
    modbus_parser.add_argument(
        "--baudrate",
        type=int,
        choices=[1200, 2400, 4800, 9600, 14400, 19200],
        required=True,
        help="Current baudrate",
    )

    modbus_parser.add_argument(
        "--bytesize",
        type=int,
        required=False,
        default=8,
        help="Bytesize",
    )

    modbus_parser.add_argument(
        "--stopbits",
        type=int,
        required=False,
        default=1,
        help="stopbits",
    )

    modbus_parser.add_argument(
        "--parity",
        type=str,
        choices=["P", "E", "N"],
        default="N",
        required=False,
        help="Parity",
    )

    modbus_sub_parser = modbus_parser.add_subparsers(
        dest="modbus_action", required=True
    )
    set_modbus_parser = modbus_sub_parser.add_parser("set")
    set_modbus_parser.add_argument(
        "--custom-value",
        type=int,
        help="Set Custom value",
    )
    set_modbus_parser.add_argument(
        "--custom-register-address",
        type=int,
        help="Register address for custom value",
    )
    set_modbus_parser.add_argument(
        "--device",
        type=str,
        choices=["cwt", "r4dcb08", "liquid-sensor", "qdw90a", "sht20", "sht30", "custom"],
        help="Choose device to set modbus address/baudrate. For custom you must provide --custom-value and --custom-register-address",
        required=True,
    )
    set_modbus_parser_group = set_modbus_parser.add_mutually_exclusive_group()
    set_modbus_parser_group.add_argument(
        "--new-address",
        type=lambda x: int(x, 0),
        help="Set new address (hex or integer / 1 - 253/)",
    )

    set_modbus_parser_group.add_argument(
        "--new-baudrate",
        type=int,
        choices=[1200, 2400, 4800, 9600, 19200],
        help="Choose new baudrate to set. CWT doesn't work on 1200.",
    )

    get_modbus_parser = modbus_sub_parser.add_parser("get")
    register_group = get_modbus_parser.add_mutually_exclusive_group(required=True)
    register_group.add_argument(
        "--register-address",
        type=int,
        help="Single register address to read",
    )
    register_group.add_argument(
        "--register-range",
        type=str,
        help="Register address range in format 'start-stop' (e.g., '1-230')",
    )
    get_modbus_parser.add_argument(
        "--register-type",
        type=str,
        choices=["input", "holding", "coil", "discrete_input"],
        help="Register type",
        required=True,
    )
    from boneio.modbus.client import VALUE_TYPES
    
    get_modbus_parser.add_argument(
        "--value-type",
        type=str,
        choices=VALUE_TYPES.keys(),
        help="Value types",
        required=True,
    )
    search_modbus_parser = modbus_sub_parser.add_parser(
        name="search",
        help="Search for device. Iterate over every address 1-253 with provided register address",
    )
    search_modbus_parser.add_argument(
        "--register-address",
        type=int,
        help="Register address",
        required=True,
    )
    search_modbus_parser.add_argument(
        "--register-type",
        type=str,
        choices=["input", "holding", "coil", "discrete_input"],
        help="Register type",
        required=True,
    )
    parser.add_argument("--version", action="version", version=__version__)
    arguments = parser.parse_args()

    return arguments


def run(
    config: str, debug: int, mqttusername: str = "", mqttpassword: str = ""
) -> int:
    """Run BoneIO."""
    import time as _time

    from yaml import YAMLError

    from boneio.core import recovery
    from boneio.core.config import load_config_from_file
    from boneio.core.events import GracefulExit
    from boneio.core.recovery import RecoveryReason, StartupFailures, describe_config_error
    from boneio.core.utils.logger import configure_logger, setup_logging
    from boneio.exceptions import ConfigurationException
    _t0 = _time.monotonic()
    setup_logging(debug_level=debug)
    _LOGGER.info("BoneIO %s starting.", __version__)
    from boneio.core.config.yaml_compat import log_yaml_backend

    log_yaml_backend()
    _LOGGER.debug("[STARTUP TIMING] after setup_logging: %.2fs", _time.monotonic() - _t0)

    # --- Initialize OLED before anything else (independent of config) ---
    # This is wrapped in try/except so the app always starts even if
    # OLED hardware is missing, broken, or display libraries aren't installed.
    try:
        from boneio.hardware.display.early_oled import (
            draw_config_error,
            draw_crash,
            draw_status,
            init_early_oled,
            note_last_failure,
        )
        init_early_oled()
        draw_status("Loading config...")
    except Exception:
        # OLED is optional — define no-op stubs so rest of the function works
        _LOGGER.debug("Early OLED not available, continuing without display")
        def draw_status(msg: str) -> None: pass  # noqa: E731
        def draw_config_error(msg: str) -> None: pass  # noqa: E731
        def draw_crash(exc: BaseException) -> None: pass  # noqa: E731
        def note_last_failure(text: str) -> None: pass  # noqa: E731

    def _recover(reason: RecoveryReason) -> int:
        recovery.start_finished()
        _hide_failure_page()
        # Imported only here: the panel's web stack costs seconds to import,
        # and a controller that starts normally never needs it.
        try:
            from boneio.webui.recovery import run_recovery

            return run_recovery(config, reason)
        except Exception as err:
            _LOGGER.error("Recovery mode is not available: %s", err, exc_info=True)
            from boneio.core.failure_page import retry_later

            return retry_later(config, reason, recovery.read_web_settings(config))

    failures = StartupFailures(config)
    after_an_error = failures.recorded
    if failures.in_crash_loop():
        _LOGGER.error(
            "boneIO crashed during startup %d times in a row. Starting the "
            "recovery panel instead, so the error can be seen and fixed.",
            failures.count,
        )
        return _recover(failures.last_reason())

    try:
        _t1 = _time.monotonic()
        _config = load_config_from_file(
            config_file=config, progress_callback=draw_status, left_out=[],  # the manager's own read tells the panel
        )
        _LOGGER.debug("[STARTUP TIMING] load_config_from_file: %.2fs", _time.monotonic() - _t1)
        if not _config:
            _LOGGER.error("Config not loaded.")
            draw_config_error("Config file is empty or missing")
            return _recover(
                RecoveryReason(kind="config", message="Config file is empty or missing", file=config)
            )
        configure_logger(log_config=_config.get("logger") or {}, debug=debug)
        web = recovery.web_settings(_config) or recovery.WebSettings()
        # Neither is ever a reason for the start to fail.
        with contextlib.suppress(Exception):
            recovery.watch_start(web)
        if after_an_error:
            with contextlib.suppress(Exception):
                from boneio.core import failure_page

                last = failures.last_reason()
                failure_page.show(web, last, trying=True)
                times = f" ({last.failures} of {recovery.CRASH_LOOP_THRESHOLD})" if last.failures else ""
                note_last_failure(f"Last error{times}: {last.error or 'crash'}")
        draw_status("Importing modules...")
        # Granular timing of runner sub-imports to find the bottleneck
        _t_a = _time.monotonic()
        from boneio.const import ACTION
        _LOGGER.debug("[RUNNER IMPORT] boneio.const: %.2fs", _time.monotonic() - _t_a)
        _t_a = _time.monotonic()
        from boneio.core.manager import Manager
        _LOGGER.debug("[RUNNER IMPORT] boneio.core.manager: %.2fs", _time.monotonic() - _t_a)
        _t_a = _time.monotonic()
        from boneio.core.messaging import MQTTClient
        _LOGGER.debug("[RUNNER IMPORT] boneio.core.messaging: %.2fs", _time.monotonic() - _t_a)
        _t_a = _time.monotonic()
        from boneio.hardware.gpio.input import get_gpio_manager
        _LOGGER.debug("[RUNNER IMPORT] boneio.hardware.gpio.input: %.2fs", _time.monotonic() - _t_a)
        _t_a = _time.monotonic()
        from boneio.runner import async_run
        _LOGGER.debug("[RUNNER IMPORT] boneio.runner (rest): %.2fs", _time.monotonic() - _t_a)
        _LOGGER.debug("[STARTUP TIMING] total before async_run: %.2fs", _time.monotonic() - _t0)

        draw_status("Starting...")

        ret = asyncio.run(
            async_run(
                config=_config,
                config_file=config,
                mqttusername=mqttusername,
                mqttpassword=mqttpassword,
                debug=debug,
            ),
        )
        _LOGGER.info("BoneIO %s exiting.", __version__)
        return ret
    except KeyboardInterrupt:
        return 0
    except GracefulExit as err:
        _LOGGER.info("Message: %s", err)
        return 0
    except (ConfigurationException, YAMLError) as err:
        reason = getattr(err, "reason", err)
        _LOGGER.error("Failed to load config. %s", reason)
        draw_config_error(str(reason)[:100])
        return _recover(describe_config_error(err, config))
    except Exception as err:
        _LOGGER.error("Unexpected error during startup: %s", err, exc_info=True)
        draw_crash(err)
        failures.record(err)
        return 1


def _hide_failure_page() -> None:
    """Give the panel's port back, if the page saying what failed has it."""
    if page := sys.modules.get("boneio.core.failure_page"):
        page.hide()


def _start_failed(err: Exception) -> int:
    """The start died before :func:`run` could deal with it, or of dealing with it.

    What it needs itself may be what is missing, so nothing is used here but
    the standard library and the two modules that need no more.
    """
    from boneio.core import recovery

    _LOGGER.error("boneIO could not start: %s", err, exc_info=True)
    argv = sys.argv
    config = next((argv[i + 1] for i, a in enumerate(argv[:-1]) if a in ("-c", "--config")), "./config.yaml")
    reason = recovery.describe_crash(err)
    reason.failures = recovery.StartupFailures(config).record(err)
    if reason.failures < recovery.CRASH_LOOP_THRESHOLD:
        return 1
    from boneio.core.failure_page import retry_later

    _hide_failure_page()
    return retry_later(config, reason, recovery.read_web_settings(config))


def run_modbus_command(
    args: argparse.Namespace,
) -> int:
    """Run BoneIO."""
    from yaml import MarkedYAMLError

    from boneio.core.events import GracefulExit
    from boneio.core.utils.logger import configure_logger, setup_logging
    from boneio.exceptions import ConfigurationException, RestartRequestException
    from boneio.modbus.cli import (
        async_run_modbus_get,
        async_run_modbus_search,
        async_run_modbus_set,
    )
    setup_logging(debug_level=args.debug)
    _LOGGER.info("BoneIO %s starting.", __version__)
    try:
        configure_logger(log_config={}, debug=args.debug)
        ret = 0
        if args.modbus_action == "set":
            ret = asyncio.run(
                async_run_modbus_set(
                    device=args.device,
                    port=args.port,
                    address=args.address,
                    baudrate=args.baudrate,
                    parity=args.parity,
                    bytesize=args.bytesize,
                    stopbits=args.stopbits,
                    new_baudrate=args.new_baudrate,
                    new_address=args.new_address,
                    custom_address=args.custom_register_address,
                    custom_value=args.custom_value,
                ),
            )
        elif args.modbus_action == "get":
            ret = asyncio.run(
                async_run_modbus_get(
                    port=args.port,
                    device_address=args.address,
                    baudrate=args.baudrate,
                    register_address=args.register_address,
                    register_type=args.register_type,
                    parity=args.parity,
                    bytesize=args.bytesize,
                    stopbits=args.stopbits,
                    value_type=args.value_type,
                    register_range=args.register_range,
                ),
            )
        else:
            ret = asyncio.run(
                async_run_modbus_search(
                    port=args.port,
                    baudrate=args.baudrate,
                    register_address=args.register_address,
                    register_type=args.register_type,
                    stopbits=args.stopbits,
                    bytesize=args.bytesize,
                    parity=args.parity,
                ),
            )
        # Ensure we always return an int
        return ret if isinstance(ret, int) else 0
    except (RestartRequestException, GracefulExit) as err:
        _LOGGER.info(err)
        return 0
    except (ConfigurationException, MarkedYAMLError) as err:
        _LOGGER.error("Failed to load config. %s Exiting.", getattr(err, "reason", err))
        return 1


def main() -> int:
    """Start boneIO."""
    try:
        return _main()
    except Exception as err:
        if sys.argv[1:2] != ["run"]:
            raise
        exit_code = _start_failed(err)
    _exit_now(exit_code)
    return exit_code


def _main() -> int:
    args = get_arguments()
    debug = args.debug

    exit_code = 0
    if args.action == "run":
        exit_code = run(
            config=args.config,
            mqttusername=args.mqttusername,
            mqttpassword=args.mqttpassword,
            debug=debug,
        )
    elif args.action == "accounts":
        from boneio.core.auth.cli import run_accounts_command

        exit_code = run_accounts_command(args=args)
    elif args.action == "modbus":
        _LOGGER.info("BoneIO Modbus helper %s .", __version__)
        exit_code = run_modbus_command(
            args=args,
        )

    if exit_code == 0:
        _LOGGER.info("Exiting with exit code %s", exit_code)
    else:
        _LOGGER.error("Exiting with exit code %s", exit_code)
    if args.action == "run":
        _exit_now(exit_code)
    return exit_code


def _exit_now(exit_code: int) -> None:
    """Leave without the interpreter taking itself apart.

    Everything that needs an orderly end has had it by now: state is saved,
    the buses are closed, the tasks are cancelled. What is left is Python
    freeing a hundred megabytes object by object, which on a controller is
    close to three seconds of full CPU - three seconds added to every restart
    and every shutdown for memory the kernel reclaims in one step anyway. The
    exit hooks still run first: they flush the log and blank the display.
    """
    import atexit

    # As a restart from the panel does: a save still being written by a
    # worker thread finishes first, and none starts after this point.
    with contextlib.suppress(Exception):
        from boneio.core.config.write_lock import CONFIG_WRITE_LOCK

        CONFIG_WRITE_LOCK.acquire(timeout=30)
    with contextlib.suppress(Exception):
        atexit._run_exitfuncs()
    with contextlib.suppress(Exception):
        sys.stdout.flush()
        sys.stderr.flush()
    os._exit(exit_code)


if __name__ == "__main__":
    sys.exit(main())
