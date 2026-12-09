"""``scansnap ix500 watch``: one PDF per Scan-button batch on an iX500.

Unlike the iX100 (manual feed, one sheet at a time), the iX500 has an ADF: one button press drains
the feeder in a single scan job. Each completed job is saved as one PDF.
"""

from __future__ import annotations

import queue
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Protocol

from ..adapters.ix500.control import RegistrationError
from ..adapters.ix500.scsi import ScsiError
from ..adapters.ix500.wire import ProtocolError
from ..core.errors import FeedError, NoPaper
from ..core.model import ScanSettings, Sheet
from ..core.pdf import jpeg_info
from .batch import log, save_pdf

RECONNECT_WAIT = 5.0


class WatchDevice(Protocol):
    @property
    def connected(self) -> bool: ...

    def connect(self) -> None: ...

    def disconnect(self) -> None: ...

    def scan(self, settings: ScanSettings, *, whiten: bool = False) -> Iterator[Sheet]: ...


class BatchRunner:
    """Saves one PDF per Scan-button press (ADF drain)."""

    def __init__(
        self,
        device: WatchDevice,
        out: Path,
        settings: ScanSettings,
        *,
        reconnect_wait: float = RECONNECT_WAIT,
        once: bool = False,
        log: Callable[[str], None] = log,
    ):
        self.device = device
        self.out = out
        self.settings = settings
        self.reconnect_wait = reconnect_wait
        self.once = once
        self.log = log
        self._presses: queue.Queue[None] = queue.Queue()
        self._quit = threading.Event()
        self._offline_logged = False

    def press(self) -> None:
        self.log("Scan button: starting a scan.")
        self._presses.put(None)

    def quit(self) -> None:
        self._quit.set()
        self._presses.put(None)

    def _connect(self) -> bool:
        try:
            self.device.connect()
            if self._offline_logged:
                self.log("Scanner is reachable again.")
                self._offline_logged = False
            return True
        except (OSError, ProtocolError, RegistrationError) as e:
            if not self._offline_logged:
                self.log(f"Scanner not reachable: {e} (retrying)")
                self._offline_logged = True
            return False

    def _scan_batch(self) -> None:
        sheets: list[Sheet] = []
        error: Exception | None = None
        try:
            for sheet in self.device.scan(self.settings):
                sheets.append(sheet)
                try:
                    channels = jpeg_info(sheet.front)[2]
                    kind = "color" if channels > 1 else "grayscale"
                except ValueError:
                    kind = "page"
                self.log(f"Page {len(sheets)}: {kind}")
        except NoPaper:
            if not sheets:
                self.log("No paper in the feeder.")
        except (OSError, ProtocolError, ScsiError, FeedError, RegistrationError) as e:
            error = e
            if not self._quit.is_set():
                self.log(f"Scan stopped: {e}")
        if sheets:
            try:
                path = save_pdf(sheets, self.out)
            except OSError as e:
                self.log(f"Saving {len(sheets)} page(s) failed: {e}")
            else:
                self.log(f"Saved {len(sheets)} page(s) → {path}")
        elif error is not None:
            self.log("No pages were saved.")

    def run(self) -> None:
        try:
            while not self._quit.is_set():
                if not self.device.connected:
                    if not self._connect():
                        if self._quit.wait(self.reconnect_wait):
                            break
                        continue
                try:
                    self._presses.get(timeout=self.reconnect_wait)
                except queue.Empty:
                    # keep the session alive / re-register after missed power-on
                    self._connect()
                    continue
                if self._quit.is_set():
                    break
                # drain extra button presses into one batch
                while True:
                    try:
                        self._presses.get_nowait()
                    except queue.Empty:
                        break
                self._scan_batch()
                if self.once:
                    break
        finally:
            self.device.disconnect()
