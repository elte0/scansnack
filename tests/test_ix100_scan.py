"""iX100 scan sequence against a simulated scanner that follows the captured sequence."""

from __future__ import annotations

import socket
import struct
import threading
from collections.abc import Iterator

import pytest

from helpers import jpeg
from scansnap.adapters.ix100 import wire
from scansnap.adapters.ix100.scanner import Scanner, mode_block, window_block
from scansnap.adapters.ix100.scsi import ScsiChannel
from scansnap.core.errors import NoPaper

MAC = bytes.fromhex("42b1d474ef89")
INFO = bytes.fromhex("00000a200000295000000a2000000e480000012c012c00000a2000000e4c0000")


def sense(key: int = 0, asc: int = 0, ascq: int = 0, eom: bool = False) -> bytes:
    d = bytearray(18)
    d[0], d[2], d[7], d[12], d[13] = 0xF0, (0x60 if eom else 0) | key, 0x0A, asc, ascq
    return bytes(d)


class MockIx100:
    """Answers like the captured iX100: one simplex JPEG read, EOM sense after the image."""

    def __init__(self, sheets: int):
        self.image = jpeg(80, 120, "white")
        self.sheets = sheets
        self.received: list[bytes] = []
        self.blocks: dict[int, bytes] = {}
        self._fed = 0
        self._sense = sense()
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        conn, _ = self.srv.accept()
        with conn:
            conn.sendall(wire.server_frame())
            while True:
                try:
                    req = wire.read_frame(conn)
                except wire.ProtocolError:
                    return
                cdb_len, in_len, out_len = struct.unpack_from(">III", req, 32)
                cdb, out = req[48 : 48 + cdb_len], req[64 : 64 + out_len]
                self.received.append(cdb)
                if out:
                    self.blocks[cdb[0]] = out
                status, data = self._handle(cdb, in_len)
                conn.sendall(wire.server_frame(b"\0" * 24 + data, status))

    def _handle(self, cdb: bytes, in_len: int) -> tuple[int, bytes]:
        op = cdb[0]
        if op == 0x03:
            s, self._sense = self._sense, sense()
            return 0, s
        if op == 0xC2:
            return 0, bytes(0x20)
        if op == 0xD5:
            return 0, bytes(8)
        if op in (0xD8, 0xE9, 0xD4):
            return 0, b""
        if op == 0xE0:
            self._fed += 1
            if self._fed > self.sheets:
                self._sense = sense(3, 0x80, 0x03)
                return 2, b""
            return 0, b""
        if op == 0x28 and cdb[2] == 0x80:
            return 0, INFO
        if op == 0x28:
            self._sense = sense(eom=True)
            return 2, b"\0\0" + self.image
        return 0, b""


@pytest.fixture
def make_mock() -> Iterator[type[MockIx100]]:
    mocks: list[MockIx100] = []

    class Tracked(MockIx100):
        def __init__(self, sheets: int):
            super().__init__(sheets)
            mocks.append(self)

    yield Tracked
    for m in mocks:
        m.srv.close()


def test_one_sheet_follows_the_captured_sequence(make_mock: type[MockIx100]) -> None:
    mock = make_mock(sheets=1)
    with ScsiChannel("127.0.0.1", MAC, port=mock.port) as ch:
        sheets = list(Scanner(ch).scan(300, "auto"))
    assert len(sheets) == 1
    assert sheets[0].front == mock.image
    assert sheets[0].back is None
    info = sheets[0].info
    assert info is not None and (info.width, info.height, info.dpi_x, info.dpi_y) == (2592, 3656, 300, 300)
    assert [c[0] for c in mock.received] == [
        0xD5,
        0xD8,
        0xE9,
        0xD4,
        0xC2,
        0x03,
        0xE0,
        0x28,
        0x03,
        0xC2,
        0x28,
        0xC2,
    ]
    assert mock.blocks[0xE9] == window_block(300, "auto")
    assert mock.blocks[0xD4] == mode_block(300, "auto")


def test_empty_feeder_raises_no_paper(make_mock: type[MockIx100]) -> None:
    mock = make_mock(sheets=0)
    with ScsiChannel("127.0.0.1", MAC, port=mock.port) as ch, pytest.raises(NoPaper):
        list(Scanner(ch).scan(300, "auto"))
