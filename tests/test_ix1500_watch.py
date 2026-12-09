from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from pathlib import Path

from scansnap.app.ix1500_watch import BatchRunner
from scansnap.core.model import ScanSettings, Sheet


class FakeDevice:
    def __init__(self) -> None:
        self.connected = False
        self.scans: list[list[Sheet] | Exception] = []

    def connect(self) -> None:
        self.connected = True

    def disconnect(self) -> None:
        self.connected = False

    def scan(self, settings: ScanSettings, **kwargs: object) -> Iterator[Sheet]:
        if not self.scans:
            return
        item = self.scans.pop(0)
        if isinstance(item, Exception):
            raise item
        yield from item


def sheet() -> Sheet:
    sof = bytes([0xFF, 0xC0, 0x00, 0x11, 0x08, 0x00, 0x01, 0x00, 0x01, 0x03])
    return Sheet(front=b"\xff\xd8" + sof + b"\xff\xd9", back=None, info=None)


def test_button_press_saves_one_pdf(tmp_path: Path) -> None:
    messages: list[str] = []
    device = FakeDevice()
    device.scans = [[sheet()]]
    runner = BatchRunner(device, tmp_path, ScanSettings("gray", 300, False), once=True, log=messages.append)
    t = threading.Thread(target=runner.run, daemon=True)
    t.start()
    time.sleep(0.05)
    runner.press(None)
    t.join(3)
    assert not t.is_alive()
    assert len(list(tmp_path.glob("*.pdf"))) == 1
    assert any("Saved 1 page(s)" in m for m in messages)
