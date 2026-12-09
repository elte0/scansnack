"""One PDF per batch: paper/button state machine, atomic saving and stop routes."""

from __future__ import annotations

import datetime as dt
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from helpers import jpeg
from scansnap.adapters.ix100.scanner import ScanStopped
from scansnap.app.ix100_cli import write_identity
from scansnap.app.ix100_watch import BatchRunner, pdf_path, save_pdf
from scansnap.core.model import ImageInfo, ScanSettings, Sheet

INFO = ImageInfo(40, 60, 60, 300, 300)


def sheet(mode: str = "RGB", color: str | tuple[int, int, int] = "white") -> Sheet:
    return Sheet(jpeg(40, 60, color, mode=mode), None, INFO)


def wait_until(predicate: Callable[[], bool], timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("condition not met in time")
        time.sleep(0.01)


class FakeDevice:
    """A scanner whose batches and paper state the test controls."""

    def __init__(self, batches: list[list[Sheet]]):
        self.batches = batches
        self.paper = False
        self.connected = True
        self.aborted = False
        self.during_batch: Callable[[], None] | None = None
        self.on_button: Callable[[], None] | None = None
        self.calls: list[tuple[ScanSettings, bool, float | None]] = []

    def connect(self) -> None:
        self.connected = True

    def disconnect(self) -> None:
        self.connected = False

    def paper_loaded(self) -> bool | None:
        return self.paper

    def abort_scan(self) -> None:
        self.aborted = True

    def scan(
        self,
        settings: ScanSettings,
        *,
        detect_color: bool = False,
        page_wait: float | None = None,
        stop: threading.Event | None = None,
        on_button: Callable[[], None] | None = None,
    ) -> Iterator[Sheet]:
        self.calls.append((settings, detect_color, page_wait))
        self.on_button = on_button
        batch = self.batches.pop(0)
        for n, page in enumerate(batch):
            yield page
            if n == 0 and self.during_batch:
                self.during_batch()
            if stop is not None and stop.is_set():
                return


@pytest.fixture
def settings() -> ScanSettings:
    return ScanSettings("color", 300, False)


def test_paper_insertion_starts_a_batch(tmp_path: Path, settings: ScanSettings) -> None:
    device = FakeDevice([[sheet()]])
    runner = BatchRunner(device, tmp_path, settings, page_wait=0, once=True)
    thread = threading.Thread(target=runner.run, daemon=True)
    thread.start()
    time.sleep(0.3)  # the runner has seen the empty feeder as its baseline
    device.paper = True
    thread.join(3)
    assert not thread.is_alive()
    assert device.batches == []
    assert len(list(tmp_path.glob("*.pdf"))) == 1


def test_paper_already_present_starts_a_batch_after_connecting(tmp_path: Path, settings: ScanSettings) -> None:
    device = FakeDevice([[sheet()]])
    device.paper = True
    messages: list[str] = []
    runner = BatchRunner(device, tmp_path, settings, page_wait=0, once=True, log=messages.append)
    runner.run()  # no button press needed
    assert device.batches == []
    assert "Paper loaded: starting a batch." in messages
    assert len(list(tmp_path.glob("*.pdf"))) == 1


def test_paper_still_loaded_after_a_batch_waits_for_the_button(tmp_path: Path, settings: ScanSettings) -> None:
    device = FakeDevice([[sheet()], [sheet()]])
    device.paper = True  # stays loaded after the first batch, as after a button stop
    messages: list[str] = []
    runner = BatchRunner(device, tmp_path, settings, page_wait=0, log=messages.append)
    thread = threading.Thread(target=runner.run, daemon=True)
    thread.start()
    wait_until(lambda: any(message.startswith("Ready:") for message in messages))
    assert len(device.calls) == 1  # the second sheet did not start a batch on its own
    time.sleep(0.3)
    assert len(device.calls) == 1
    runner.press()
    wait_until(lambda: len(device.calls) == 2)
    runner.quit()
    thread.join(3)
    assert not thread.is_alive()
    assert len(list(tmp_path.glob("*.pdf"))) == 2


def test_button_press_ends_the_batch_at_the_next_page(tmp_path: Path, settings: ScanSettings) -> None:
    messages: list[str] = []
    device = FakeDevice([[sheet(), sheet()]])
    runner = BatchRunner(device, tmp_path, settings, page_wait=30, once=True, log=messages.append)
    device.during_batch = runner.press
    runner.press()
    runner.run()
    path = next(tmp_path.glob("*.pdf"))
    assert b"/Count 1 " in path.read_bytes()  # only the page already in progress
    assert "Scan button: starting a batch." in messages
    assert "Scan button: finishing the batch." in messages


def test_scan_button_seen_in_the_c2_status_ends_the_batch(tmp_path: Path, settings: ScanSettings) -> None:
    messages: list[str] = []
    device = FakeDevice([[sheet(), sheet()]])
    runner = BatchRunner(device, tmp_path, settings, page_wait=30, once=True, log=messages.append)
    # The real scanner reports a mid-batch press in C2, and the watch loop turns it into press().
    device.during_batch = lambda: device.on_button()  # pyright: ignore[reportOptionalCall]
    runner.press()
    runner.run()
    assert "Scan button: finishing the batch." in messages
    path = next(tmp_path.glob("*.pdf"))
    assert b"/Count 1 " in path.read_bytes()


def test_power_off_ends_the_batch_and_saves_the_pages(tmp_path: Path, settings: ScanSettings) -> None:
    messages: list[str] = []
    device = FakeDevice([[sheet(), sheet()]])
    runner = BatchRunner(device, tmp_path, settings, page_wait=30, once=True, log=messages.append)
    device.during_batch = runner.power_off
    runner.press()
    runner.run()
    assert device.aborted
    assert "Scanner switched off or lid closed: finishing the batch." in messages
    path = next(tmp_path.glob("*.pdf"))
    assert b"/Count 1 " in path.read_bytes()


def test_connect_failure_is_logged_once_until_recovered(
    tmp_path: Path, settings: ScanSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scansnap.app import ix100_watch

    monkeypatch.setattr(ix100_watch, "RECONNECT_WAIT", 0.01)
    monkeypatch.setattr(ix100_watch, "INITIAL_PAPER_WAIT", 0.01)
    messages: list[str] = []

    class FlakyConnect(FakeDevice):
        def __init__(self) -> None:
            super().__init__([])
            self.attempts = 0

        def connect(self) -> None:
            self.attempts += 1
            if self.attempts < 3:
                raise OSError("no route")
            self.connected = True

    flaky = FlakyConnect()
    flaky.connected = False  # force the runner to connect
    runner = BatchRunner(flaky, tmp_path, settings, once=True, log=messages.append)
    thread = threading.Thread(target=runner.run, daemon=True)
    thread.start()
    wait_until(lambda: "Scanner is reachable again." in messages)
    runner.quit()
    thread.join(3)
    assert not thread.is_alive()
    retry = [m for m in messages if m.startswith("Scanner not reachable:")]
    assert len(retry) == 1
    assert messages.count("Scanner is reachable again.") == 1


def test_missing_next_sheet_ends_the_batch_and_says_why(tmp_path: Path, settings: ScanSettings) -> None:
    messages: list[str] = []
    device = FakeDevice([[sheet()]])
    runner = BatchRunner(device, tmp_path, settings, page_wait=0, once=True, log=messages.append)
    runner.press()
    runner.run()
    assert "No next sheet within 0 s: finishing the batch." in messages


def test_mid_scan_stop_button_sense_discards_the_whole_batch(tmp_path: Path, settings: ScanSettings) -> None:
    messages: list[str] = []

    class StopDevice(FakeDevice):
        def scan(self, *a, **kw):  # type: ignore[override]
            yield sheet()
            raise ScanStopped

    device = StopDevice([[]])
    runner = BatchRunner(device, tmp_path, settings, page_wait=20, once=True, log=messages.append)
    runner.press()
    runner.run()
    assert any("batch aborted, nothing was saved" in message for message in messages)
    assert not any("Scan stopped:" in message for message in messages)
    assert "Page 1: color" in messages  # it was read, but then discarded
    assert not list(tmp_path.glob("*.pdf"))


def test_grayscale_and_color_pages_are_logged(tmp_path: Path, settings: ScanSettings) -> None:
    messages: list[str] = []
    device = FakeDevice([[sheet("L"), sheet()]])
    runner = BatchRunner(device, tmp_path, settings, page_wait=0, once=True, log=messages.append)
    runner.press()
    runner.run()
    assert any("Page 1: grayscale" in message for message in messages)
    assert any("Page 2: color" in message for message in messages)


def test_save_pdf_writes_atomically_and_avoids_collisions(tmp_path: Path) -> None:
    when = dt.datetime(2026, 12, 8, 14, 31, 5)
    first = save_pdf([sheet(), sheet()], tmp_path, when=when)
    second = save_pdf([sheet()], tmp_path, when=when)
    assert first.name == "scan-2026-12-08_14.31.05.pdf"
    assert second.name == "scan-2026-12-08_14.31.05-2.pdf"
    assert first.read_bytes().startswith(b"%PDF-1.4")
    assert not list(tmp_path.glob(".*.tmp"))


def test_pdf_path_uses_the_timestamp(tmp_path: Path) -> None:
    when = dt.datetime(2026, 1, 2, 3, 4, 5)
    assert pdf_path(tmp_path, when).name == "scan-2026-01-02_03.04.05.pdf"


def test_identity_can_be_written_from_the_options(tmp_path: Path) -> None:
    import argparse

    path = tmp_path / "ix100.json"
    args = argparse.Namespace(identity=path, host_id="36017202ed400000", host_mac="42b1d474ef89", host_port=55265)
    write_identity(args)
    assert '"host_id": "36017202ed400000"' in path.read_text()
    assert '"mac": "42b1d474ef89"' in path.read_text()
    assert '"host_port": 55265' in path.read_text()


def test_identity_options_must_be_a_pair(tmp_path: Path) -> None:
    import argparse

    args = argparse.Namespace(
        identity=tmp_path / "ix100.json", host_id="36017202ed400000", host_mac=None, host_port=55265
    )
    with pytest.raises(SystemExit):
        write_identity(args)
