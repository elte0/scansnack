"""The iX100 as a ``ports.scanner.ScannerPort``: reserve on HCA, scan on SCA, release."""

from __future__ import annotations

import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

from ...core.images import has_color, process, to_gray
from ...core.model import ScannerCapabilities, ScanSettings, Sheet
from ...core.report import DeviceDiagnostics
from . import wire
from .control import Control, ControlError, HostIdentity
from .discovery import Heartbeat, ScannerInfo, discover, local_ip_for
from .identity import DEFAULT_PATH, load_or_create, local_mac
from .notify import BUTTON, POWER_OFF, POWER_ON, STARTUP_PORT, Listener, Notification
from .scanner import DPIS, FEEDER_EMPTY, NEXT_PAGE_TIMEOUT, Scanner, release
from .scsi import ScsiChannel, ScsiError

DISCOVERY_ATTEMPTS = 3
PAPER_POLL = 0.25
POLL_RETRY = 1.0
POLL_FAILURES = 4


def nearest_dpi(dpi: int) -> int:
    return min(DPIS, key=lambda d: abs(d - dpi))


class Device:
    """iX100 behind a fixed IP.

    Reserve/release uses HCA (0x11/0x12). Scanning uses SCA (53218), same framing as ix500.
    """

    def __init__(
        self,
        ip: str,
        identity_path: Path = DEFAULT_PATH,
        *,
        page: str = "auto",
        # The iX100 already delivers the page upright (unlike the iX1500); a rotation would flip it.
        rotate: bool = False,
        crop: bool = True,
        on_button: Callable[[], None] | None = None,
        on_power_off: Callable[[], None] | None = None,
    ):
        self.ip, self.identity_path = ip, identity_path
        self.page, self.rotate, self.crop = page, rotate, crop
        self.on_button = on_button
        self.on_power_off = on_power_off
        self.info: ScannerInfo | None = None
        self.ident: HostIdentity | None = None
        self._lock = threading.Lock()
        self._registered = False
        self._heartbeat: Heartbeat | None = None
        self._listeners: list[Listener] = []
        self._paper: bool | None = None
        self._scanning = threading.Event()
        self._closed = threading.Event()
        self._poll_lock = threading.Lock()
        self._poll_stop: threading.Event | None = None
        self._poller: threading.Thread | None = None
        self._scan_ch: ScsiChannel | None = None
        self.inquiry: tuple[str, str, str] | None = None
        self.stage = "idle"

    def diagnostics(self) -> DeviceDiagnostics:
        info, ident = self.info, self.ident
        fields = {"Model": info.model if info else "iX100 family (VENS), not identified yet"}
        if info:
            fields["Interface version"] = str(info.if_version)
        if self.inquiry:
            fields["Product"] = f"{self.inquiry[0]} {self.inquiry[1]}"
            fields["Firmware"] = self.inquiry[2]
        fields |= {
            "Registered": str(self._registered),
            "Last step": self.stage,
            "Heartbeat running": str(self._heartbeat is not None and self._heartbeat.alive),
            "Notification listeners": str(len(self._listeners)),
            "Paper poller running": str(self._poller is not None and self._poller.is_alive()),
            "Paper loaded": str(self._paper),
            "Page size": self.page,
        }
        private: list[str] = [self.ip]
        if info:
            private += [info.mac, info.name, info.serial, info.paired_ip, info.paired_host_id]
        if ident:
            private += [ident.host_id.hex(), ident.mac.hex()]
        return DeviceDiagnostics(fields, tuple(private))

    @property
    def connected(self) -> bool:
        return self._registered

    @property
    def capabilities(self) -> ScannerCapabilities:
        """Only 300 dpi/automatic page size is verified; the iX100 scans one side and feeds manually."""
        return ScannerCapabilities(dpis=(300,), duplex=False, manual_feed=True)

    def paper_loaded(self) -> bool | None:
        return self._paper

    def abort_scan(self) -> None:
        """Wakes a scan blocked on the scan channel (power off, shutdown); safe from any thread."""
        ch = self._scan_ch
        if ch is not None:
            ch.interrupt()

    def _poll(self, stop: threading.Event) -> None:
        ch: ScsiChannel | None = None
        failures = 0
        try:
            while not stop.is_set():
                wait = PAPER_POLL
                with self._poll_lock:
                    if self._scanning.is_set() or not self._registered or self.ident is None:
                        if ch is not None:
                            ch.close()
                            ch = None
                        self._paper = None
                        failures = 0
                    else:
                        try:
                            if ch is None:
                                ch = ScsiChannel(self.ip, self.ident.mac, timeout=3.0)
                            self._paper = not ch.hardware_status()[3] & FEEDER_EMPTY
                            failures = 0
                        except (OSError, ScsiError, wire.ProtocolError):
                            self._paper = None
                            if ch is not None:
                                ch.close()
                                ch = None
                            wait = POLL_RETRY
                            failures += 1
                            if failures >= POLL_FAILURES:
                                self._registered = False
                stop.wait(wait)
        finally:
            if ch is not None:
                ch.close()
            self._paper = None

    def _discover(self, mac: bytes) -> ScannerInfo:
        for _ in range(DISCOVERY_ATTEMPTS):
            if found := discover(mac, target=self.ip, timeout=1.0):
                return found[0]
        raise ConnectionError(f"no iX100 answers at {self.ip}")

    def _register(self) -> None:
        if self.ident is None:
            raise ConnectionError("not connected")
        self.stage = "discovery"
        self.info = self._discover(self.ident.mac)
        ctl = Control(self.ip, self.ident)
        host_ip = local_ip_for(self.ip)
        self.stage = "reserving (HCA 0x11)"
        ctl.reserve(host_ip)
        self.stage = "inquiry after reserve"
        with ScsiChannel(self.ip, self.ident.mac, timeout=10.0) as ch:
            self.inquiry = ch.inquiry()
            try:
                ch.hardware_status()
            except (OSError, ScsiError, wire.ProtocolError):
                pass
        self._registered = True
        self.stage = "reserved"

    def connect(self) -> None:
        with self._lock:
            self._closed.clear()
            if self.ident is None:
                mac = local_mac(self.ip)
                paired = None if self.identity_path.exists() else self._discover(mac).paired_host_id
                self.ident = load_or_create(self.identity_path, paired, mac)
            if not self._registered:
                self._register()
            if self._heartbeat is not None and not self._heartbeat.alive:
                self._heartbeat.close()
                self._heartbeat = None
            if self._heartbeat is None:
                self._heartbeat = Heartbeat(self.ip, self.ident.mac)
                self._heartbeat.start()
            for dead in [listener for listener in self._listeners if not listener.alive]:
                dead.close()
                self._listeners.remove(dead)
            listening = {listener.port for listener in self._listeners}
            for port in (self.ident.host_port, STARTUP_PORT):
                if port in listening:
                    continue
                try:
                    self._listeners.append(Listener(self.ip, port, self._notified))
                    print(f"Listening for scanner notices on UDP {port}.", file=sys.stderr, flush=True)
                except OSError as e:
                    print(f"UDP {port} not available: {e}", file=sys.stderr)
            if self._poller is None or not self._poller.is_alive():
                self._poll_stop = threading.Event()
                self._poller = threading.Thread(target=self._poll, args=(self._poll_stop,), daemon=True)
                self._poller.start()

    def _notified(self, note: Notification) -> None:
        if self._closed.is_set():
            return
        print(f"Scanner notice: event {note.event:#04x}, counter {note.counter}.", file=sys.stderr, flush=True)
        if note.event == BUTTON and self.on_button:
            self.on_button()
        elif note.event == POWER_OFF:
            self._registered = False
            if self.on_power_off:
                self.on_power_off()
        elif note.event == POWER_ON:
            with self._lock:
                if self._closed.is_set():
                    return
                self._registered = False
                try:
                    self._register()
                except (OSError, wire.ProtocolError, ControlError) as e:
                    print(f"Registering after power on failed: {e}", file=sys.stderr)

    def disconnect(self) -> None:
        self._closed.set()
        with self._lock:
            listeners, self._listeners = self._listeners, []
            heartbeat, self._heartbeat = self._heartbeat, None
            poller, stop = self._poller, self._poll_stop
            self._poller = self._poll_stop = None
            was_registered = self._registered
            self._registered = False
            scan_ch = self._scan_ch
            ident = self.ident
        if scan_ch is not None:
            scan_ch.interrupt()
        if stop is not None:
            stop.set()
        for listener in listeners:
            listener.close()
        if heartbeat is not None:
            heartbeat.close()
        if poller is not None:
            poller.join(5)
        if was_registered and ident is not None:
            try:
                Control(self.ip, ident).release()
            except Exception as e:  # noqa: BLE001
                print(f"HCA release failed: {e}", file=sys.stderr)

    def scan(
        self,
        settings: ScanSettings,
        *,
        whiten: bool = False,
        detect_color: bool = False,
        page_wait: float | None = None,
        stop: threading.Event | None = None,
        on_button: Callable[[], None] | None = None,
    ) -> Iterator[Sheet]:
        """Scan a batch. ``detect_color`` converts pages without color content to grayscale.

        ``page_wait`` is how long to wait for the next sheet; ``stop`` ends the batch at the next
        page boundary (the physical Scan button or power off). ``on_button`` is called when the
        scanner reports a Scan press in its C2 status while it waits for the next sheet, so the batch
        can finish and save. A press while a page is scanned raises ``ScanStopped`` instead: the
        scanner stopped the page and the whole batch is discarded.
        """
        self.connect()
        assert self.ident is not None
        dpi = nearest_dpi(settings.dpi)
        wait = NEXT_PAGE_TIMEOUT if page_wait is None else page_wait

        def fix(jpeg: bytes) -> bytes:
            if self.rotate or self.crop or whiten:
                jpeg = process(jpeg, dpi, rotate=self.rotate, crop=self.crop, whiten_background=whiten)
            if settings.mode == "gray":
                return to_gray(jpeg)
            if detect_color and not has_color(jpeg):
                return to_gray(jpeg)
            return jpeg

        self._scanning.set()
        with self._poll_lock:
            pass
        failed = False
        self.stage = f"scanning ({settings.mode}, {dpi} dpi, page {self.page})"
        try:
            with ScsiChannel(self.ip, self.ident.mac) as ch:
                self._scan_ch = ch
                for sheet in Scanner(ch).scan(dpi, self.page, page_wait=wait, stop=stop, on_button=on_button):
                    yield Sheet(fix(sheet.front), None, sheet.info)
        except BaseException:
            failed = True
            raise
        finally:
            self._scan_ch = None
            if not failed:
                self.stage = "scan finished, releasing SCA"
            try:
                release(self.ip, self.ident.mac)
            except (OSError, ScsiError, wire.ProtocolError) as e:
                if not failed:
                    raise
                print(f"Releasing the scanner failed: {e}", file=sys.stderr)
            finally:
                self._scanning.clear()
