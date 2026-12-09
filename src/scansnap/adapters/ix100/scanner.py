"""Scan sequence on the iX100 scan channel (TCP 53218).

Verified against one real ScanSnap Home Wi-Fi scan capture (1 page, colour, 300 dpi, simplex);
multi-page manual feeding (three sheets) verified on the live scanner.
See docs/protocol-ix100.md. The command family matches ix500 (D5/D8/E9/D4/C2/03/E0/28/D6),
but the parameter blocks and image framing differ; iX100 is simplex and returns JPEG image data.
"""

from __future__ import annotations

import struct
import threading
import time
from collections.abc import Callable, Iterator

from ...core.errors import FeedError, NoPaper
from ...core.model import ImageInfo, Sheet
from . import wire
from .scsi import CHECK_CONDITION, ScsiChannel, ScsiError, Sense
from .wire import ProtocolError

READ_LEN = 0x300000
MAX_IMAGE = 64 << 20
DPIS = (150, 200, 300, 600)

FEEDER_EMPTY = 0x80  # C2 byte 3, confirmed on the live iX100 (same layout as the iX500)
# C2 byte 4 bit 0. Pressing the physical Scan button while a scan job is running sends no UDP
# notice; the button shows up here instead (confirmed on the live iX100, three presses were
# visible as three pulses). At idle the scanner also sends the UDP notice, so that path stays.
SCAN_BUTTON = 0x01
# Wait for the next manual sheet. The capture switched byte 18 from 0x54 to 0x53 after ~9.3 s,
# but the live iX100 kept byte 18 at 0x64 with an empty feeder and with a sheet inserted.
NEXT_PAGE_TIMEOUT = 10.0
NEXT_PAGE_POLL = 0.25

# Only the captured 300 dpi / page auto case is verified. Both parameter blocks are sent
# byte-for-byte as captured: earlier attempts to derive them from the doc put the dpi fields
# in the wrong place and the scanner rejected E9 with sense 5/0x26.
E9_BLOCK_300_AUTO = bytes.fromhex("012c012c000028800000a5430500000000000000000000000000000000000000")
D4_BLOCK_300_AUTO = bytes.fromhex(
    "000101010000c18080d080808000000100000000"
    "0000000000000000000000300010012c012c0581"
    "0d00000028800000a54304000000000000000000"
    "0000000000000000000000000000000000000000"
)
VERIFIED = {("auto", 300)}


class ScanStopped(Exception):
    """The Scan button stopped the job on the scanner side (sense 3/80/20).

    Pressing the button during a page stops the transport immediately; the scanner then answers
    the next command with this sense. It is the user's stop, not an error.
    """


def check_dpi(dpi: int) -> int:
    if dpi not in DPIS:
        raise ValueError(f"dpi must be one of {DPIS}")
    return dpi


def _check_settings(dpi: int, page: str) -> None:
    if (page, dpi) not in VERIFIED:
        raise ValueError(
            f"iX100 scan parameters are only verified for page='auto', dpi=300 "
            f"(got page={page!r}, dpi={dpi}); see docs/protocol-ix100.md"
        )


def window_block(dpi: int, page: str = "auto") -> bytes:
    """E9 data block (32 B), captured byte-for-byte for 300 dpi / page auto."""
    _check_settings(check_dpi(dpi), page)
    return E9_BLOCK_300_AUTO


def mode_block(dpi: int, page: str = "auto") -> bytes:
    """D4 data block (80 B), captured byte-for-byte for 300 dpi / page auto."""
    _check_settings(check_dpi(dpi), page)
    return D4_BLOCK_300_AUTO


def parse_image_info(d: bytes) -> ImageInfo:
    """Parse the READ INFO response (``28 00 80 00 ...``).

    Captured 32-byte payload (300 dpi):
    ``00000a20 00002950 00000a20 00000e48 0000 012c 012c 0000 0a20 0000 0e4c 0000``
    => width 2592, height 3656, dpi 300. The dpi pair is 2-byte aligned at +18/+20,
    unlike the iX500 layout; the exact meaning of +4 (10576) is unknown.
    """
    if len(d) < 22:
        raise ProtocolError(f"short image info {d.hex()}")
    w = struct.unpack_from(">I", d, 0)[0]
    hmax = struct.unpack_from(">I", d, 4)[0]
    h = struct.unpack_from(">I", d, 12)[0]
    dx, dy = struct.unpack_from(">HH", d, 18)
    if not (0 < w < 20000 and 0 < h < 20000):
        raise ProtocolError(f"implausible image size {w}x{h}: {d.hex()}")
    return ImageInfo(w, hmax or h, h, dx or 300, dy or dx or 300)


def _sense_error(msg: str, sense: Sense) -> Exception:
    reason = sense.medium_error
    return FeedError(reason, str(sense)) if reason else ScsiError(msg, sense)


def _read_cdb() -> bytes:
    # Observed: 28 00 00 02 00 00 30 00 00 00 00 00 (front, index 0)
    return bytes([0x28, 0, 0x00, 0x02, 0x00, 0x00]) + READ_LEN.to_bytes(3, "big") + bytes([0, 0, 0])


def _info_cdb() -> bytes:
    # Observed: 28 00 80 00 00 00 00 00 20 00 00 00
    return bytes([0x28, 0, 0x80, 0, 0, 0, 0, 0, 0x20, 0, 0, 0])


def _extract_jpeg(data: bytes) -> bytes:
    start = data.find(b"\xff\xd8\xff")
    if start < 0:
        raise ScsiError(f"no JPEG marker in scan data ({len(data)} bytes)")
    end = data.rfind(b"\xff\xd9")
    if end < start:
        raise ScsiError("truncated JPEG in scan data")
    return data[start : end + 2]


class Scanner:
    """Scan sequence on an open scan channel. iX100 is simplex (front side only)."""

    def __init__(self, channel: ScsiChannel):
        self.ch = channel
        self._button_clear = False  # a Scan press only counts after the button was released

    def _status(self) -> bytes:
        """C2 status, turning the scanner's stop-button sense into ``ScanStopped``."""
        try:
            return self.ch.hardware_status()
        except ScsiError as e:
            if e.sense is not None and e.sense.stop_button:
                raise ScanStopped from e
            raise

    def _checked(self, cdb: bytes, out: bytes = b"", in_len: int = 0):
        try:
            return self.ch.checked(cdb, out, in_len)
        except ScsiError as e:
            if e.sense is not None and e.sense.stop_button:
                raise ScanStopped from e
            raise

    def _read_image(self) -> bytes:
        """Read one image. iX100 returns JPEG data in a CHECK CONDITION response (EOM)."""
        parts: list[bytes] = []
        for _chunk in range(256):
            r = self.ch.command(_read_cdb(), in_len=READ_LEN)
            sense = self.ch.request_sense() if r.status == CHECK_CONDITION else None
            if sense is not None and sense.stop_button:
                raise ScanStopped
            if sense is not None and not sense.eom:
                raise _sense_error("read failed", sense)
            if r.status not in (0, CHECK_CONDITION):
                raise ScsiError(f"read status {r.status}")
            # Strip the 2-byte per-chunk header when present (same convention as ix500).
            data = r.data[2:] if len(r.data) >= 2 else r.data
            parts.append(data)
            if sum(map(len, parts)) > MAX_IMAGE:
                raise ScsiError(f"image larger than {MAX_IMAGE >> 20} MB without an end")
            if sense is not None:  # EOM
                return _extract_jpeg(b"".join(parts))
            # UNVERIFIED: multi-chunk continuation never observed on iX100.
        raise ScsiError("image has more than 256 chunks")

    def _saw_button(self, status: bytes) -> bool:
        """Whether these C2 bytes show a Scan press that was not seen before."""
        if status[4] & SCAN_BUTTON:
            # The press that started the batch may still be visible right after E0, so only a
            # press that follows a released button counts; otherwise the batch would end after
            # its first page. Every status read also clears the bit, so this must run on each one.
            return self._button_clear
        self._button_clear = True
        return False

    def _next_page(
        self,
        timeout: float | None = None,
        stop: threading.Event | None = None,
        on_button: Callable[[], None] | None = None,
    ) -> bool:
        """Whether another sheet is inserted within the manual-feed window.

        The live iX100 reports the feeder bit (C2 byte 3) and keeps byte 18 at ``0x64`` both with
        an empty feeder and after a sheet is inserted. The capture showed ``0x54`` -> ``0x53``
        after about 9 s, but that transition was not reproducible live, so the batch ends when no
        sheet arrives within ``timeout`` (default 10 s, mirroring ScanSnap Home in the capture).
        ``stop`` ends the wait immediately at a page boundary (Scan button or power off).

        A Scan press during a running job sends no UDP notice; it appears as C2 byte 4 bit 0
        instead. ``on_button`` is called when that bit rises and the wait ends after the current
        page. ``# UNVERIFIED: the meaning of byte 18 and whether the bit is a latch.``
        """
        deadline = time.monotonic() + (NEXT_PAGE_TIMEOUT if timeout is None else timeout)
        while True:
            if stop is not None and stop.is_set():
                return False
            status = self._status()
            if self._saw_button(status):
                if on_button is not None:
                    on_button()
                if stop is not None:
                    stop.set()
                return False
            if not status[3] & FEEDER_EMPTY:
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            wait = min(NEXT_PAGE_POLL, remaining)
            if stop is not None:
                if stop.wait(wait):
                    return False
            else:
                time.sleep(wait)

    def scan(
        self,
        dpi: int = 300,
        page: str = "auto",
        *,
        page_wait: float | None = None,
        stop: threading.Event | None = None,
        on_button: Callable[[], None] | None = None,
    ) -> Iterator[Sheet]:
        """Scan sheets until the manual feeder stays empty (simplex). Raises NoPaper before page 1."""
        ch = self.ch
        check_dpi(dpi)
        # Image-stream setup matches the capture exactly.
        self._checked(bytes.fromhex("d50000000808"), out=b"\0" * 8, in_len=8)
        self._checked(bytes.fromhex("d80000000000"))
        self._checked(bytes.fromhex("e9000000000000200000"), out=window_block(dpi, page))
        self._checked(bytes.fromhex("d40000005000"), out=mode_block(dpi, page))
        # This read consumes a press that started the batch, so a press during the page can be
        # told apart from it. UNVERIFIED: whether the bit is a latch or the live level.
        try:
            self._button_clear = not bool(ch.hardware_status()[4] & SCAN_BUTTON)
        except ScsiError as e:
            if e.sense is not None and e.sense.stop_button:
                # A stop left over from before the batch. The sense is already cleared; treat the
                # press as consumed so that it does not end the batch after its first page.
                self._button_clear = False
            else:
                raise
        ch.request_sense()

        sheets = 0
        while True:
            r = ch.command(bytes.fromhex("e00000000000"))  # E0 feed/start
            if r.status == CHECK_CONDITION:
                sense = ch.request_sense()
                if sense.stop_button:
                    raise ScanStopped
                if sense.no_paper:
                    if sheets == 0:
                        raise NoPaper("no paper in feeder")
                    return
                raise _sense_error("feed failed", sense)
            if r.status:
                raise ScsiError(f"feed status {r.status}")

            front = self._read_image()
            # _read_image() consumed the REQUEST SENSE for the image CHECK CONDITION (EOM).
            # Capture then: C2, READ INFO, C2 polls. A Scan press while this page was scanned
            # shows up in that first C2, or as the scanner's stop sense (3/80/20) on one of these
            # commands. Either way the page that was just read is kept and the batch ends after it.
            pressed = False
            info: ImageInfo | None = None
            try:
                pressed = self._saw_button(self._status())
                info = parse_image_info(self._checked(_info_cdb(), in_len=0x20).data)
                pressed = self._saw_button(self._status()) or pressed
            except ScanStopped:
                pressed = True
            sheets += 1
            yield Sheet(front, None, info)
            if pressed and (stop is None or not stop.is_set()):
                if on_button is not None:
                    on_button()
                if stop is not None:
                    stop.set()
                return
            if not self._next_page(page_wait, stop, on_button):
                return


def release(ip: str, mac: bytes) -> None:
    """End scan session: D8 then D6 on a fresh connection (matches capture stream 73)."""
    with ScsiChannel(ip, mac, timeout=10.0) as ch:
        try:
            ch.hardware_status()
        except (OSError, ScsiError, wire.ProtocolError):
            pass
        try:
            ch.checked(bytes.fromhex("d80000000000"))
        except (OSError, ScsiError, wire.ProtocolError):
            pass
        ch.checked(bytes.fromhex("d60000000000"))
