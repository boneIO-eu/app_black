"""Other controllers found on the network with avahi-browse."""

from __future__ import annotations

import asyncio
import logging
import os

import pytest

from boneio.core.net import mdns

# Real avahi-browse output, the interesting lines of it: one controller seen on
# several interfaces, two more on eth0, IPv6 and unresolved lines among them.
SAMPLE = """\
+;eth0;IPv4;blk3361e9;_boneio._tcp;local
=;veth5ede1d0;IPv6;blk239bb2;_boneio._tcp;local;blk239bb2.local;fe80::18fa:eff:fe3f:da6f;8443;"api=1" "effective_serial=blk239bb2" "proto=https" "board=1.1" "device_type=32x10a" "name=boneIO Black 32x10A" "serial=blk239bb2"
=;eth0;IPv6;blk3361e9;_boneio._tcp;local;blk3361e9.local;fe80::4a84:9dff:fe33:61e9;8090;"effective_serial=blk3361e9" "proto=http" "board=0.8" "device_type=32x10a" "name=black2" "serial=blk3361e9"
=;eth0;IPv4;blk3361e9;_boneio._tcp;local;blk3361e9.local;192.168.50.31;8090;"effective_serial=blk3361e9" "proto=http" "board=0.8" "device_type=32x10a" "name=black2" "serial=blk3361e9"
=;eth0;IPv4;blk239bb2;_boneio._tcp;local;blk239bb2.local;192.168.50.149;8443;"api=1" "effective_serial=blk239bb2" "proto=https" "board=1.1" "device_type=32x10a" "name=boneIO Black 32x10A" "serial=blk239bb2"
=;eth0;IPv4;blkfda742;_boneio._tcp;local;blkfda742.local;192.168.50.53;8443;"effective_serial=blkfda742" "proto=https" "board=1.1" "device_type=cover mix" "name=boneIO Black Cover Mix" "serial=blkfda742"
=;lo;IPv4;blk239bb2;_boneio._tcp;local;blk239bb2.local;127.0.0.1;8443;"api=1" "effective_serial=blk239bb2" "proto=https" "board=1.1" "device_type=32x10a" "name=boneIO Black 32x10A" "serial=blk239bb2"
"""


def _line(*txt: str, host: str = "192.168.1.5", port: str = "8443", iface: str = "eth0") -> str:
    records = " ".join(f'"{record}"' for record in txt)
    return f"=;{iface};IPv4;x;_boneio._tcp;local;x.local;{host};{port};{records}\n"


def _fake_browse(tmp_path, monkeypatch, output: str, *, hang: bool = False):
    """Put an avahi-browse on PATH that prints ``output``; returns its pid file."""
    (tmp_path / "output").write_text(output, encoding="utf-8")
    script = tmp_path / "avahi-browse"
    script.write_text(
        f"#!/bin/sh\necho $$ > {tmp_path}/pid\n/bin/cat {tmp_path}/output\n" + ("exec /bin/sleep 30\n" if hang else "")
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    return tmp_path / "pid"


def _assert_reaped(pid_file) -> None:
    # A zombie still takes the signal; only a reaped process is gone.
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)


async def test_reads_the_controllers_around(tmp_path, monkeypatch):
    _fake_browse(tmp_path, monkeypatch, SAMPLE)
    found = await mdns.browse()
    assert [(c.serial, c.host, c.port, c.api, c.https) for c in found] == [
        ("blk239bb2", "127.0.0.1", 8443, True, True),
        ("blk239bb2", "192.168.50.149", 8443, True, True),
        ("blk3361e9", "192.168.50.31", 8090, False, False),
        ("blkfda742", "192.168.50.53", 8443, False, True),
    ]
    assert (found[3].name, found[3].device_type) == ("boneIO Black Cover Mix", "cover mix")


async def test_every_address_that_announces_a_serial_is_told_once(tmp_path, monkeypatch):
    """Which of them is the controller only its certificate says."""
    lines = [
        _line("serial=blk1", host="192.168.1.7"),
        _line("serial=BLK1", host="192.168.1.5", port="9443"),
        _line("serial=blk1", host="192.168.1.7", iface="wlan0"),
        _line("serial=blk1", host="192.168.1.5"),
    ]
    expected = [("192.168.1.5", 8443), ("192.168.1.5", 9443), ("192.168.1.7", 8443)]
    for output in ("".join(lines), "".join(reversed(lines))):
        _fake_browse(tmp_path, monkeypatch, output)
        assert [(c.host, c.port) for c in await mdns.browse()] == expected


async def test_own_serials_are_left_out(tmp_path, monkeypatch):
    _fake_browse(tmp_path, monkeypatch, SAMPLE)
    found = await mdns.browse(own_serials=[" BLK_239bb2 ", "blk3361e9"])
    assert [c.serial for c in found] == ["blkfda742"]


async def test_decodes_what_avahi_escapes(tmp_path, monkeypatch):
    # As libavahi writes "Garaż; "góra" \ 2": bytes in decimal, quote and backslash escaped.
    name = r"name=Gara\197\188; \"g\195\179ra\" \\ 2"
    _fake_browse(tmp_path, monkeypatch, _line(name, "serial=blk1", "proto=https"))
    [found] = await mdns.browse()
    assert found.name == 'Garaż; "góra" \\ 2'
    assert (found.serial, found.https) == ("blk1", True)


async def test_effective_serial_wins(tmp_path, monkeypatch):
    _fake_browse(tmp_path, monkeypatch, _line("serial=blk1", "effective_serial=old_1"))
    [found] = await mdns.browse()
    assert (found.serial, found.name) == ("old_1", "old_1")


async def test_unreadable_lines_do_not_lose_the_others(tmp_path, monkeypatch):
    bad = [
        "=;eth0;IPv4;cut",
        _line("serial=blk2", port="0"),
        _line("serial=blk3", port="65536"),
        _line("serial=blk4", port="x"),
        _line("serial=blk5", host="evil.example"),
        _line("serial=../etc"),
        _line(f"serial={'a' * 65}"),
        _line("name=no serial"),
    ]
    output = "".join(line.rstrip("\n") + "\n" for line in bad) + _line("serial=blk9")
    _fake_browse(tmp_path, monkeypatch, output)
    assert [c.serial for c in await mdns.browse()] == ["blk9"]


async def test_text_from_the_network_is_capped_and_printable(tmp_path, monkeypatch):
    name = r"name=a\010b\027" + "c" * 500
    _fake_browse(tmp_path, monkeypatch, _line(name, "device_type=" + "d" * 500, "serial=blk1"))
    [found] = await mdns.browse()
    assert found.name == "ab" + "c" * 62
    assert found.device_type == "d" * 64


async def test_without_the_program_nothing_is_found(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("PATH", str(tmp_path))
    with caplog.at_level(logging.INFO, logger=mdns.__name__):
        assert await mdns.browse() == []
    assert "avahi-browse" in caplog.text


async def test_time_out_keeps_what_was_read_and_reaps_the_process(tmp_path, monkeypatch):
    cut = "=;eth0;IPv4;x;_boneio._tcp;local;x.local;192.168.1.6;84"
    pid_file = _fake_browse(tmp_path, monkeypatch, _line("serial=blk1") + cut, hang=True)
    found = await asyncio.wait_for(mdns.browse(timeout=0.5), 5)
    assert [c.serial for c in found] == ["blk1"]
    _assert_reaped(pid_file)


async def test_cancelling_reaps_the_process(tmp_path, monkeypatch):
    pid_file = _fake_browse(tmp_path, monkeypatch, "", hang=True)
    task = asyncio.create_task(mdns.browse(timeout=20))
    async with asyncio.timeout(5):
        while not pid_file.exists() or not pid_file.read_text():
            await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    _assert_reaped(pid_file)
