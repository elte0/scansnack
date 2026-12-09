"""Scanner search across models: iX1500 (``ssNR``) and iX500/iX100 (``VENS``) behind one locator."""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from ..adapters.ix100.locator import Ix100Locator
from ..adapters.ix500.locator import Ix500Locator
from ..adapters.ix1500.locator import Ix1500Locator
from ..adapters.scansnap_wifi.wire import SSNR, VENS, greeting_magic
from ..core.fixes import Fixes
from ..core.model import FoundScanner
from ..ports.scanner import ScannerPort

Model = Literal["ix100", "ix500", "ix1500"]
MAGICS: dict[bytes, Model] = {SSNR: "ix1500"}
NAMES: dict[Model, str] = {
    "ix100": "ScanSnap iX100",
    "ix500": "ScanSnap iX500",
    "ix1500": "ScanSnap iX1500",
}
ATTEMPTS = 3


class AutoLocator:
    """Finds supported models; :meth:`open` picks the adapter for the given IP."""

    def __init__(self, fixes: Fixes | None = None) -> None:
        self.ix1500 = Ix1500Locator(fixes=fixes)
        self.ix500 = Ix500Locator()
        self.ix100 = Ix100Locator()
        self.models: dict[str, Model] = {}

    def discover(self, timeout: float = 3.0) -> list[FoundScanner]:
        found = {s.ip: s for s in self.ix1500.discover(timeout)}
        found.update({s.ip: s for s in self.ix500.discover(timeout)})
        found.update({s.ip: s for s in self.ix100.discover(timeout)})
        return list(found.values())

    def reachable(self, ip: str, timeout: float = 1.5) -> bool:
        return (
            self.ix1500.reachable(ip, timeout) or self.ix500.reachable(ip, timeout) or self.ix100.reachable(ip, timeout)
        )

    def _identify_vens(self, ip: str, timeout: float) -> FoundScanner | None:
        # VENS is shared by iX500 and iX100; disambiguate via discovery model name.
        found = self.ix100.identify(ip, timeout=timeout)
        if found is not None:
            self.models[ip] = "ix100"
            return found
        found = self.ix500.identify(ip, timeout=timeout)
        if found is not None:
            self.models[ip] = "ix500"
            return found
        # Greeting said VENS but discovery didn't answer: default to ix500 for compatibility.
        self.models[ip] = "ix500"
        return FoundScanner(ip, NAMES["ix500"], NAMES["ix500"])

    def identify(self, ip: str, timeout: float = 1.5) -> FoundScanner | None:
        """One greeting instead of asking both adapters (no UDP where possible)."""
        try:
            magic = greeting_magic(ip, timeout=timeout)
        except OSError:
            return None
        if magic == SSNR:
            self.models[ip] = "ix1500"
            return FoundScanner(ip, NAMES["ix1500"], NAMES["ix1500"])
        if magic == VENS:
            return self._identify_vens(ip, timeout)
        return None

    def model(self, ip: str) -> Model:
        """Model at ``ip`` (remembered per IP). Raises ConnectionError if no ScanSnap answers."""
        if ip in self.models:
            return self.models[ip]
        error: Exception | None = None
        for _ in range(ATTEMPTS):
            try:
                magic = greeting_magic(ip)
            except OSError as e:
                error = e
                continue
            if magic == SSNR:
                self.models[ip] = "ix1500"
                return "ix1500"
            if magic == VENS:
                self._identify_vens(ip, 1.5)
                return self.models[ip]
            error = ConnectionError(f"unknown greeting {magic!r}")
        raise ConnectionError(f"no ScanSnap answers at {ip}: {error}")

    def open(self, ip: str, *, on_button: Callable[[], None] | None = None) -> ScannerPort:
        model = self.model(ip)
        if model == "ix100":
            return self.ix100.open(ip, on_button=on_button)
        if model == "ix500":
            return self.ix500.open(ip, on_button=on_button)
        return self.ix1500.open(ip, on_button=on_button)
