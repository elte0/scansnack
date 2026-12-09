"""``scansnap ix100 watch``: one PDF per manual-feed batch, started by paper or the Scan button.

The iX100 has a single button, so the button toggles a batch: a press while idle starts a scan, a
press while scanning ends the batch at the next page boundary. Paper has no second copy of the
button: inserting a sheet while idle starts a batch immediately, and a sheet that is already in
the feeder when the app (re)connects starts by itself, so the app can run headless. A batch ends when
no further sheet arrives within ``page_wait`` seconds, when the Scan button is pressed while it waits
for the next sheet, or when the scanner is switched off (lid closed). A press while a page is being
scanned aborts the batch and nothing is saved, because the scanner stops that page and may leave the
sheet in the feeder.
"""

from __future__ import annotations

import datetime as dt
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Protocol

from ..adapters.ix100.control import ControlError
from ..adapters.ix100.scanner import ScanStopped
from ..adapters.ix100.scsi import ScsiError
from ..adapters.ix100.wire import ProtocolError
from ..core.errors import FeedError, NoPaper
from ..core.model import ScanSettings, Sheet
from ..core.pdf import jpeg_info, jpegs_to_pdf

IDLE_POLL = 0.1
INITIAL_PAPER_WAIT = 3.0
RECONNECT_WAIT = 5.0


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


class WatchDevice(Protocol):
    """What the runner needs from a scanner (``adapters.ix100.device.Device``)."""

    @property
    def connected(self) -> bool: ...

    def connect(self) -> None: ...

    def disconnect(self) -> None: ...

    def paper_loaded(self) -> bool | None: ...

    def abort_scan(self) -> None: ...

    def scan(
        self,
        settings: ScanSettings,
        *,
        detect_color: bool = False,
        page_wait: float | None = None,
        stop: threading.Event | None = None,
        on_button: Callable[[], None] | None = None,
    ) -> Iterator[Sheet]: ...


def pdf_path(out: Path, when: dt.datetime) -> Path:
    """A free ``scan-YYYY-MM-DD_HH.MM.SS.pdf`` name in ``out`` (``-2``, ``-3`` … on collision)."""
    stem = f"scan-{when:%Y-%m-%d_%H.%M.%S}"
    path = out / f"{stem}.pdf"
    n = 2
    while path.exists():
        path = out / f"{stem}-{n}.pdf"
        n += 1
    return path


def save_pdf(sheets: list[Sheet], out: Path, *, when: dt.datetime | None = None) -> Path:
    """Writes all pages as one PDF, atomically (temp file + rename). Returns the file name."""
    out.mkdir(parents=True, exist_ok=True)
    pages = [sheet.front for sheet in sheets]
    dpis = [sheet.info.dpi_x if sheet.info else 300 for sheet in sheets]
    data = jpegs_to_pdf(pages, dpis)
    path = pdf_path(out, when or dt.datetime.now())
    tmp = path.with_name(f".{path.name}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return path


class BatchRunner:
    """State machine around a scanner: idle → batch → idle, driven by paper, button and power."""

    def __init__(
        self,
        device: WatchDevice,
        out: Path,
        settings: ScanSettings,
        *,
        detect_color: bool = False,
        page_wait: float = 20.0,
        reconnect_wait: float = RECONNECT_WAIT,
        once: bool = False,
        log: Callable[[str], None] = log,
    ):
        self.device = device
        self.out = out
        self.settings = settings
        self.detect_color = detect_color
        self.page_wait = page_wait
        self.reconnect_wait = reconnect_wait
        self.once = once
        self.log = log
        self._started = threading.Event()
        self._stop = threading.Event()
        self._quit = threading.Event()
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._batch = False
        self._offline_logged = False

    # Callbacks wired to the device (run on its notification threads).
    def press(self) -> None:
        """The single Scan button: start while idle, stop the current batch while scanning."""
        with self._lock:
            starting = not self._batch
            if starting:
                self._started.set()
            else:
                self._stop.set()
        self.log("Scan button: starting a batch." if starting else "Scan button: finishing the batch.")
        self._wake.set()

    def power_off(self) -> None:
        """Lid closed / scanner switched off: end the batch and wake a blocked read."""
        with self._lock:
            active = self._batch
            if active:
                self._stop.set()
        self.log("Scanner switched off or lid closed: finishing the batch." if active else "Scanner switched off.")
        self._wake.set()
        self.device.abort_scan()

    def quit(self) -> None:
        self.log("Shutting down: saving the pages scanned so far.")
        self._quit.set()
        self._stop.set()
        self._wake.set()
        self.device.abort_scan()

    def _pause(self, seconds: float) -> None:
        self._wake.wait(seconds)
        self._wake.clear()

    def _connect(self) -> bool:
        try:
            self.device.connect()
            if self._offline_logged:
                self.log("Scanner is reachable again.")
                self._offline_logged = False
            return True
        except (OSError, ProtocolError, ControlError) as e:
            if not self._offline_logged:
                self.log(f"Scanner not reachable: {e} (retrying)")
                self._offline_logged = True
            return False

    def _wait_for_start(self, autostart: bool) -> bool:
        """True when a batch should start; False when quitting or when the connection was lost.

        ``autostart`` starts a batch on paper that is already loaded right after a new connection
        was made, so the app can run headless (switch the scanner on with a sheet in the feeder).
        Paper that is still loaded when a batch ends does not start again on its own; that waits
        for the button or a new sheet, so the last page is not fed twice.
        """
        self._wake.clear()
        paper = self.device.paper_loaded()
        deadline = time.monotonic() + INITIAL_PAPER_WAIT
        # Establish the baseline first, so that a sheet from a previous batch is not an "edge" and
        # waits for the button.
        while paper is None and not self._quit.is_set() and self.device.connected:
            if self._started.is_set():
                self._started.clear()
                return True
            if time.monotonic() >= deadline:
                break
            self._pause(IDLE_POLL)
            paper = self.device.paper_loaded()
        if paper and autostart and not self._quit.is_set():
            self.log("Paper loaded: starting a batch.")
            return True
        if paper is None:
            self.log("Ready: insert paper or press Scan.")
        else:
            self.log(f"Ready: insert paper or press Scan (paper {'present' if paper else 'absent'}).")

        while not self._quit.is_set():
            if self._started.is_set():
                self._started.clear()
                return True
            if not self.device.connected:
                return False
            current = self.device.paper_loaded()
            if current is not None:
                if paper is False and current:
                    return True
                paper = current
            self._pause(IDLE_POLL)
        return False

    def _scan_batch(self) -> None:
        self._stop.clear()
        with self._lock:
            self._batch = True
            # A press that arrived just before the batch became active is a stop request, not the
            # press that started it (that one was consumed by _wait_for_start).
            if self._started.is_set():
                self._started.clear()
                self._stop.set()
        self._wake.clear()
        sheets: list[Sheet] = []
        aborted = False
        error: Exception | None = None
        try:
            for sheet in self.device.scan(
                self.settings,
                detect_color=self.detect_color,
                page_wait=self.page_wait,
                stop=self._stop,
                on_button=self.press,
            ):
                sheets.append(sheet)
                channels = jpeg_info(sheet.front)[2]
                self.log(f"Page {len(sheets)}: {'color' if channels > 1 else 'grayscale'}")
        except NoPaper:
            self.log("No paper in the feeder.")
        except ScanStopped:
            # The physical Scan button stopped the page transport mid-page (sense 3/80/20). The
            # batch is aborted: nothing is saved, not even pages that were already read, because
            # the scanner left the stopped sheet in the feeder and the batch is incomplete.
            aborted = True
            self.log(
                "Scan button: batch aborted, nothing was saved. "
                "Remove the sheet from the feeder if the scanner stopped it."
            )
        except (OSError, ProtocolError, ScsiError, FeedError, ControlError) as e:
            error = e
            if not self._quit.is_set():
                self.log(f"Scan stopped: {e}")
        finally:
            with self._lock:
                self._batch = False
        if not aborted and not self._stop.is_set() and not self._quit.is_set() and error is None:
            self.log(f"No next sheet within {self.page_wait:g} s: finishing the batch.")
        if not aborted and sheets:
            try:
                path = save_pdf(sheets, self.out)
            except OSError as e:
                self.log(f"Saving {len(sheets)} page(s) failed: {e}")
            else:
                self.log(f"Saved {len(sheets)} page(s) → {path}")
        elif error is not None:
            self.log("No pages were saved.")

    def run(self) -> None:
        fresh = True  # the first sheet after a (re)connect starts on its own
        try:
            while not self._quit.is_set():
                if not self.device.connected:
                    fresh = True
                    if not self._connect():
                        self._pause(self.reconnect_wait)
                        continue
                if not self._wait_for_start(fresh):
                    continue
                fresh = False
                self._scan_batch()
                if self.once:
                    break
        finally:
            self.device.disconnect()
