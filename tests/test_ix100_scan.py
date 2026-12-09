"""iX100 scan sequence against a simulated scanner that follows the captured sequence."""

from __future__ import annotations

import socket
import struct
import threading
import time
from collections.abc import Iterator

import pytest

from helpers import jpeg
from scansnap.adapters.ix100 import scanner, wire
from scansnap.adapters.ix100.device import Device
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
    """Answers like the live iX100: simplex JPEG reads and a feeder bit in the C2 status."""

    def __init__(self, sheets: int, next_sheet_delay: int = 0):
        self.image = jpeg(80, 120, "white")
        self.sheets = sheets
        self.next_sheet_delay = next_sheet_delay
        self.received: list[bytes] = []
        self.blocks: dict[int, bytes] = {}
        self._fed = 0
        self._gap_polls = 0
        self.empty_gap_polls = 0
        self.button = False  # C2 byte 4 bit 0: a Scan button press held down
        self.latch = False  # a press the next status read reports and clears
        self.press_on_read = False  # the user presses Scan while the page image is read
        self._sense = sense()
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _c2(self) -> bytes:
        d = bytearray(0x20)
        pressed = self.button or self.latch
        self.latch = False  # a status read consumes a latched press
        d[4] = 0x01 if pressed else 0x00  # byte 4 bit 0: Scan button (live iX100)
        d[5], d[16], d[17], d[18] = 1, 0xE0, 0x80, 0x64  # byte 18 is 0x64 on the live scanner
        if self._fed < self.sheets:
            if self._fed == 0 or self._gap_polls >= self.next_sheet_delay:
                d[3] = 0x00  # paper loaded
            else:
                d[3] = 0x80  # still waiting for the next sheet
                self._gap_polls += 1
                self.empty_gap_polls += 1
        else:
            d[3] = 0x80  # feeder empty, batch ends after the wait window
        return bytes(d)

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
            return 0, self._c2()
        if op == 0xD5:
            return 0, bytes(8)
        if op in (0xD8, 0xE9, 0xD4):
            return 0, b""
        if op == 0xE0:
            self._fed += 1
            self._gap_polls = 0
            if self._fed > self.sheets:
                self._sense = sense(3, 0x80, 0x03)
                return 2, b""
            return 0, b""
        if op == 0x28 and cdb[2] == 0x80:
            return 0, INFO
        if op == 0x28:
            self._sense = sense(eom=True)
            if self.press_on_read:
                self.latch = True  # a Scan press while this page was being scanned
            return 2, b"\0\0" + self.image
        return 0, b""


@pytest.fixture(autouse=True)
def fast_batch_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scanner, "NEXT_PAGE_TIMEOUT", 0.0)
    monkeypatch.setattr(scanner, "NEXT_PAGE_POLL", 0.0)


@pytest.fixture
def make_mock() -> Iterator[type[MockIx100]]:
    mocks: list[MockIx100] = []

    class Tracked(MockIx100):
        def __init__(self, sheets: int, next_sheet_delay: int = 0):
            super().__init__(sheets, next_sheet_delay)
            mocks.append(self)

    yield Tracked
    for m in mocks:
        m.srv.close()


def test_capabilities_match_the_verified_settings() -> None:
    caps = Device("127.0.0.1").capabilities
    assert caps.dpis == (300,) and caps.duplex is False and caps.manual_feed is True


def test_default_orientation_is_not_rotated() -> None:
    # The scanner already delivers the page upright; the iX1500's 180° rotation would flip it.
    assert Device("127.0.0.1").rotate is False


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
        0xC2,
    ]
    assert mock.blocks[0xE9] == window_block(300, "auto")
    assert mock.blocks[0xD4] == mode_block(300, "auto")


def test_two_sheets_are_scanned_in_one_batch(make_mock: type[MockIx100]) -> None:
    mock = make_mock(sheets=2)
    with ScsiChannel("127.0.0.1", MAC, port=mock.port) as ch:
        sheets = list(Scanner(ch).scan(300, "auto"))
    assert len(sheets) == 2
    assert [s.front for s in sheets] == [mock.image, mock.image]
    assert [c[0] for c in mock.received].count(0xE0) == 2
    assert [c[0] for c in mock.received].count(0x28) == 4  # image + info per sheet


def test_waits_for_the_next_sheet_before_continuing(
    make_mock: type[MockIx100], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scanner, "NEXT_PAGE_TIMEOUT", 1.0)
    monkeypatch.setattr(scanner, "NEXT_PAGE_POLL", 0.01)
    mock = make_mock(sheets=2, next_sheet_delay=3)
    with ScsiChannel("127.0.0.1", MAC, port=mock.port) as ch:
        sheets = list(Scanner(ch).scan(300, "auto"))
    assert len(sheets) == 2
    # Empty C2 statuses between the pages do not end the batch while the wait window is open.
    assert mock.empty_gap_polls == 3
    assert [c[0] for c in mock.received].count(0xE0) == 2


def test_empty_feeder_raises_no_paper(make_mock: type[MockIx100]) -> None:
    mock = make_mock(sheets=0)
    with ScsiChannel("127.0.0.1", MAC, port=mock.port) as ch, pytest.raises(NoPaper):
        list(Scanner(ch).scan(300, "auto"))


def test_stop_ends_the_next_sheet_wait(make_mock: type[MockIx100], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scanner, "NEXT_PAGE_POLL", 0.01)
    mock = make_mock(sheets=2, next_sheet_delay=1000)  # the second sheet never appears
    stop = threading.Event()
    timer = threading.Timer(0.2, stop.set)
    timer.start()
    started = time.monotonic()
    try:
        with ScsiChannel("127.0.0.1", MAC, port=mock.port) as ch:
            sheets = list(Scanner(ch).scan(300, "auto", page_wait=30, stop=stop))
    finally:
        timer.cancel()
    assert len(sheets) == 1  # the page already in progress is kept
    assert time.monotonic() - started < 2.0
    assert mock.empty_gap_polls > 0


def test_stop_button_sense_during_next_page_wait_ends_cleanly(
    make_mock: type[MockIx100], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scanner, "NEXT_PAGE_POLL", 0.01)
    mock = make_mock(sheets=2, next_sheet_delay=1000)

    def handle(cdb: bytes, in_len: int) -> tuple[int, bytes]:
        # The button was pressed after the post-page C2 reads: the scanner stops the job and
        # reports 3/80/20 on the next status poll.
        if cdb[0] == 0xC2 and mock.empty_gap_polls >= 2:
            mock._sense = sense(3, 0x80, 0x20)  # pyright: ignore[reportPrivateUsage]
            return 2, b""
        return MockIx100._handle(mock, cdb, in_len)  # pyright: ignore[reportPrivateUsage]

    mock._handle = handle  # type: ignore[method-assign]
    with ScsiChannel("127.0.0.1", MAC, port=mock.port) as ch:
        with pytest.raises(scanner.ScanStopped):
            list(Scanner(ch).scan(300, "auto", page_wait=30))


def test_scan_button_in_c2_ends_the_next_sheet_wait(
    make_mock: type[MockIx100], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scanner, "NEXT_PAGE_POLL", 0.01)
    mock = make_mock(sheets=2, next_sheet_delay=1000)  # the second sheet never appears
    presses: list[bool] = []
    timer = threading.Timer(0.2, lambda: setattr(mock, "button", True))
    timer.start()
    try:
        with ScsiChannel("127.0.0.1", MAC, port=mock.port) as ch:
            sheets = list(Scanner(ch).scan(300, "auto", page_wait=30, on_button=lambda: presses.append(True)))
    finally:
        timer.cancel()
    assert len(sheets) == 1  # the page already in progress is kept
    assert presses == [True]


def test_button_latch_at_start_does_not_end_the_batch_immediately(
    make_mock: type[MockIx100], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The press that started a batch can still be latched when the scan session begins.
    monkeypatch.setattr(scanner, "NEXT_PAGE_POLL", 0.01)
    mock = make_mock(sheets=2, next_sheet_delay=1000)
    mock.latch = True
    presses: list[bool] = []
    with ScsiChannel("127.0.0.1", MAC, port=mock.port) as ch:
        sheets = list(Scanner(ch).scan(300, "auto", page_wait=0.3, on_button=lambda: presses.append(True)))
    assert len(sheets) == 1  # ended by the page wait, not by the stale press
    assert presses == []


def test_press_while_the_page_is_scanned_ends_the_batch_after_that_page(
    make_mock: type[MockIx100], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scanner, "NEXT_PAGE_POLL", 0.01)
    mock = make_mock(sheets=2, next_sheet_delay=1000)
    mock.press_on_read = True  # pressed before "Page 1" could be reported
    presses: list[bool] = []
    with ScsiChannel("127.0.0.1", MAC, port=mock.port) as ch:
        sheets = list(Scanner(ch).scan(300, "auto", page_wait=30, on_button=lambda: presses.append(True)))
    assert len(sheets) == 1  # the page being scanned is kept
    assert presses == [True]


def test_stop_button_sense_after_the_image_keeps_that_page(
    make_mock: type[MockIx100], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The scanner can also answer the first C2 after the image with 3/80/20 instead of the button
    # bit. The image is complete, so it is reported and the batch ends after it.
    monkeypatch.setattr(scanner, "NEXT_PAGE_POLL", 0.01)
    mock = make_mock(sheets=2, next_sheet_delay=1000)
    reads = {"n": 0}

    def handle(cdb: bytes, in_len: int) -> tuple[int, bytes]:
        if cdb[0] == 0x28 and cdb[2] != 0x80:
            result = MockIx100._handle(mock, cdb, in_len)  # pyright: ignore[reportPrivateUsage]
            reads["n"] += 1
            return result
        if cdb[0] == 0xC2 and reads["n"] == 1:
            mock._sense = sense(3, 0x80, 0x20)  # pyright: ignore[reportPrivateUsage]
            return 2, b""
        return MockIx100._handle(mock, cdb, in_len)  # pyright: ignore[reportPrivateUsage]

    mock._handle = handle  # type: ignore[method-assign]
    presses: list[bool] = []
    with ScsiChannel("127.0.0.1", MAC, port=mock.port) as ch:
        sheets = list(Scanner(ch).scan(300, "auto", page_wait=30, on_button=lambda: presses.append(True)))
    assert len(sheets) == 1  # the image that was read is kept
    assert sheets[0].front == mock.image
    assert sheets[0].info is None  # READ INFO was skipped after the stop
    assert presses == [True]


def test_stop_button_sense_during_image_read_ends_cleanly(make_mock: type[MockIx100]) -> None:
    # A press mid-scan can also stop the transport during the image read itself (sense 3/80/20).
    mock = make_mock(sheets=1)
    mock._sense = sense(3, 0x80, 0x20)  # pyright: ignore[reportPrivateUsage]

    def read_stop(cdb: bytes, in_len: int) -> tuple[int, bytes]:
        if cdb[0] == 0x28 and cdb[2] != 0x80:
            mock._sense = sense(3, 0x80, 0x20)  # pyright: ignore[reportPrivateUsage]
            return 2, b""
        return MockIx100._handle(mock, cdb, in_len)  # pyright: ignore[reportPrivateUsage]

    mock._handle = read_stop  # type: ignore[method-assign]
    with ScsiChannel("127.0.0.1", MAC, port=mock.port) as ch:
        with pytest.raises(scanner.ScanStopped):
            list(Scanner(ch).scan(300, "auto"))


def test_page_wait_overrides_the_default(make_mock: type[MockIx100]) -> None:
    mock = make_mock(sheets=1)
    started = time.monotonic()
    with ScsiChannel("127.0.0.1", MAC, port=mock.port) as ch:
        sheets = list(Scanner(ch).scan(300, "auto", page_wait=0.05))
    assert len(sheets) == 1
    assert time.monotonic() - started < 2.0
