from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from scansnap.app.ix500_watch import BatchRunner
from scansnap.core.model import ScanSettings, Sheet


class FakeDevice:
    def __init__(self) -> None:
        self.connected = True
        self.scans: list[list[Sheet] | Exception] = []
        self.on_button = None

    def connect(self) -> None:
        self.connected = True

    def disconnect(self) -> None:
        self.connected = False

    def scan(self, settings: ScanSettings, *, whiten: bool = False) -> Iterator[Sheet]:
        if not self.scans:
            return
        item = self.scans.pop(0)
        if isinstance(item, Exception):
            raise item
        yield from item


def sheet() -> Sheet:
    # Minimal JPEG-like bytes with SOF0 marker: 1x1, 3 components (color).
    sof = bytes([0xFF, 0xC0, 0x00, 0x11, 0x08, 0x00, 0x01, 0x00, 0x01, 0x03])
    return Sheet(front=b"\xff\xd8" + sof + b"\xff\xd9", back=None, info=None)


def wait_until(predicate: Callable[[], bool], timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("condition not met in time")
        time.sleep(0.01)


def test_button_press_saves_one_pdf(tmp_path: Path) -> None:
    messages: list[str] = []
    device = FakeDevice()
    device.scans = [[sheet(), sheet()]]
    runner = BatchRunner(device, tmp_path, ScanSettings("color", 300, True), once=True, log=messages.append)
    t = threading.Thread(target=runner.run, daemon=True)
    t.start()
    time.sleep(0.05)
    runner.press()
    t.join(3)
    assert not t.is_alive()
    pdfs = list(tmp_path.glob("*.pdf"))
    assert len(pdfs) == 1
    assert any("Saved 2 page(s)" in m for m in messages)


def test_connect_failure_is_logged_once(tmp_path: Path) -> None:
    messages: list[str] = []
    device = FakeDevice()
    device.connected = False
    attempts = {"n": 0}

    def connect() -> None:
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise OSError("no route")
        device.connected = True

    device.connect = connect  # type: ignore[method-assign]
    runner = BatchRunner(
        device,
        tmp_path,
        ScanSettings("color", 300, True),
        once=True,
        reconnect_wait=0.01,
        log=messages.append,
    )
    t = threading.Thread(target=runner.run, daemon=True)
    t.start()
    wait_until(lambda: "Scanner is reachable again." in messages)
    runner.quit()
    t.join(3)
    retry = [m for m in messages if m.startswith("Scanner not reachable:")]
    assert len(retry) == 1
