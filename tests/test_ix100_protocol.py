"""iX100 protocol blocks and parsing, checked against a real ScanSnap Home Wi-Fi capture."""

from __future__ import annotations

import datetime as dt
import ipaddress
from pathlib import Path

import pytest

from scansnap.adapters.ix100 import control, discovery, scanner
from scansnap.adapters.ix100.identity import load_or_create

IDENT = control.HostIdentity(
    host_id=bytes.fromhex("36017202ed400000"),
    mac=bytes.fromhex("42b1d474ef89"),
)

# Captured op 0x11 reserve body (wire frame minus the leading length), 2026-12-07 15:26:34.
CAPTURED_RESERVE = bytes.fromhex(
    "56454e53000000110000000042b1d474ef89000000000000000000000006"
    "1e000000000000000001c0a8b2410000d7e1313735313334313736313739"
    "000000000000000000000000000000000000000000000000000000000000"
    "00000000000007ea0c070f1a220036017202ed400000fffff1f000000000"
    "00000000"
)
CAPTURED_RELEASE = bytes.fromhex("56454e53000000120000000042b1d474ef8900000000000100000000")

# Captured discovery reply (132 B) from the live iX100.
CAPTURED_DISCOVERY = bytes.fromhex(
    "56454e530000000000060030ffffffffc0a8b2240000cfe20000cfe38425"
    "3f4e0c0800000000000169583130302d4146314843313435303500000000"
    "000000000000000000000000000000000000000000000000000000000000"
    "00000000000000000000000000005363616e536e61702069583130302020"
    "0000000036017202ed400000"
)

# Captured READ INFO payload (response frame bytes 40..), 300 dpi.
CAPTURED_INFO = bytes.fromhex("00000a200000295000000a2000000e480000012c012c00000a2000000e4c0000")

CAPTURED_E9 = bytes.fromhex("012c012c000028800000a5430500000000000000000000000000000000000000")
CAPTURED_D4 = bytes.fromhex(
    "000101010000c18080d08080800000010000000000000000000000000000"
    "00300010012c012c05810d00000028800000a54304000000000000000000"
    "0000000000000000000000000000000000000000"
)


def test_reserve_body_matches_capture() -> None:
    now = dt.datetime(2026, 12, 7, 15, 26, 34)
    body = control.reserve_body(IDENT, "192.168.178.65", now=now)
    assert body == CAPTURED_RESERVE
    assert len(body) == 124


def test_reserve_body_is_not_a_detached_copy() -> None:
    # Regression: ``payload = body[32:]`` used to drop every payload field silently.
    body = control.reserve_body(IDENT, "192.0.2.77", now=dt.datetime(2026, 1, 2, 3, 4, 5))
    assert body[40:44] == ipaddress.IPv4Address("192.0.2.77").packed
    assert body[44:48] == (55265).to_bytes(4, "big")
    assert body[96:104] == bytes.fromhex("07ea010203040500")
    assert body[104:112] == IDENT.host_id
    assert body[112:116] == bytes.fromhex("fffff1f0")


def test_release_body_matches_capture() -> None:
    assert control.release_body(IDENT) == CAPTURED_RELEASE


def test_parameter_blocks_match_capture() -> None:
    assert scanner.window_block(300, "auto") == CAPTURED_E9
    assert scanner.mode_block(300, "auto") == CAPTURED_D4
    assert len(CAPTURED_E9) == 32 and len(CAPTURED_D4) == 80


@pytest.mark.parametrize(("dpi", "page"), [(150, "auto"), (300, "a4"), (600, "auto")])
def test_unverified_scan_parameters_are_rejected(dpi: int, page: str) -> None:
    with pytest.raises(ValueError, match="only verified"):
        scanner.window_block(dpi, page)


def test_parse_image_info_matches_capture() -> None:
    info = scanner.parse_image_info(CAPTURED_INFO)
    assert (info.width, info.height, info.dpi_x, info.dpi_y) == (2592, 3656, 300, 300)


def test_parse_image_info_rejects_garbage() -> None:
    with pytest.raises(scanner.ProtocolError):
        scanner.parse_image_info(b"\0" * 8)


def test_parse_discovery_reply() -> None:
    info = discovery.parse_reply(CAPTURED_DISCOVERY, "192.168.178.36")
    assert info is not None
    assert (info.model, info.name, info.serial) == ("ScanSnap iX100", "iX100-AF1HC14505", "AF1HC14505")
    assert (info.data_port, info.control_port) == (53218, 53219)
    assert info.mac == "84:25:3f:4e:0c:08"
    assert info.if_version == 6
    assert info.paired_host_id == IDENT.host_id.hex()


def test_discovery_reply_from_another_sender_is_ignored() -> None:
    assert discovery.parse_reply(CAPTURED_DISCOVERY, "192.168.178.99") is None
    assert discovery.parse_reply(CAPTURED_DISCOVERY[:64], "192.168.178.36") is None


def test_identity_file_keeps_the_paired_host_values(tmp_path: Path) -> None:
    path = tmp_path / "ix100.json"
    written = load_or_create(path, IDENT.host_id, IDENT.mac, 55265)
    loaded = load_or_create(path)
    assert (loaded.host_id, loaded.mac, loaded.host_port) == (IDENT.host_id, IDENT.mac, 55265)
    assert (written.host_id, written.auth_key) == (IDENT.host_id, IDENT.auth_key)
