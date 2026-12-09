"""``ports.scanner.ScannerLocator`` for the iX100."""

from __future__ import annotations

import socket
from collections.abc import Callable
from pathlib import Path

from ...core.model import FoundScanner
from ..scansnap_wifi.wire import VENS, greeting_magic
from .control import CONTROL_PORT
from .device import Device
from .discovery import discover
from .identity import DEFAULT_PATH, local_mac


def _is_ix100(model: str, name: str) -> bool:
    text = f"{model} {name}".lower()
    return "ix100" in text


class Ix100Locator:
    def __init__(self, identity_path: Path = DEFAULT_PATH):
        self.identity_path = identity_path

    def discover(self, timeout: float = 3.0) -> list[FoundScanner]:
        return [
            FoundScanner(s.ip, s.name, s.model, s.serial)
            for s in discover(local_mac(), timeout=timeout)
            if _is_ix100(s.model, s.name)
        ]

    def reachable(self, ip: str, timeout: float = 1.5) -> bool:
        try:
            with socket.create_connection((ip, CONTROL_PORT), timeout=timeout):
                return True
        except OSError:
            return False

    def identify(self, ip: str, timeout: float = 1.5) -> FoundScanner | None:
        try:
            magic = greeting_magic(ip, timeout=timeout)
        except OSError:
            return None
        if magic != VENS:
            return None
        # VENS is shared by iX500 and iX100; confirm via discovery reply model string.
        found = discover(local_mac(ip), target=ip, timeout=timeout)
        for s in found:
            if s.ip == ip and _is_ix100(s.model, s.name):
                return FoundScanner(s.ip, s.name, s.model, s.serial)
        return None

    def open(self, ip: str, *, on_button: Callable[[], None] | None = None) -> Device:
        return Device(ip, self.identity_path, on_button=on_button)
