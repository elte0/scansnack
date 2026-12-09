"""``scansnap watch`` (iX1500): one PDF per Scan-button batch.

The iX1500 drains the feeder on a button press (ADF). Each completed scan job is saved as one PDF.
This is experimental: it uses the same session model as ``listen``.
"""

from __future__ import annotations

import queue
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Protocol

from ..adapters.ix1500.button import Notification
from ..adapters.ix1500.wire import ProtocolError
from ..core.errors import FeedError, NoPaper
from ..core.model import ScanSettings, Sheet
from ..core.pdf import jpeg_info
from .batch import log, save_pdf

RECONNECT_WAIT = 5.0


class WatchDevice(Protocol):
    def connect(self) -> None: ...

    def disconnect(self) -> None: ...

    def scan(
        self,
        settings: ScanSettings,
        *,
        whiten: bool = False,
        select: bool = True,
        pair: bool = False,
        handshake: bool = True,
        heartbeat: bool = True,
    ) -> Iterator[Sheet]: ...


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
        self._presses: queue.Queue[Notification | None] = queue.Queue()
        self._quit = threading.Event()
        self._offline_logged = False

    def press(self, note: Notification | None = None) -> None:
        self.log("Scan button: starting a scan.")
        self._presses.put(note)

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
        except (OSError, ProtocolError) as e:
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
                channels = jpeg_info(sheet.front)[2]
                self.log(f"Page {len(sheets)}: {'color' if channels > 1 else 'grayscale'}")
        except NoPaper:
            if not sheets:
                self.log("No paper in the feeder.")
        except (OSError, ProtocolError, FeedError) as e:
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
                if not self._connect():
                    if self._quit.wait(self.reconnect_wait):
                        break
                    continue
                try:
                    self._presses.get(timeout=self.reconnect_wait)
                except queue.Empty:
                    # keep session alive / reconnect after drop
                    self._connect()
                    continue
                if self._quit.is_set():
                    break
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
