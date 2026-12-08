"""Persistent host identity for the iX100."""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import uuid
from pathlib import Path

from .control import HostIdentity

__all__ = ["DEFAULT_PATH", "interface_mac", "load_or_create", "local_mac"]

DEFAULT_PATH = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "scansnap-bridge" / "ix100.json"
_MAC = re.compile(r"\b([0-9a-f]{2}(?::[0-9a-f]{2}){5})\b", re.IGNORECASE)
_PLACEHOLDER_MAC = bytes.fromhex("020000000000")


def _run(*cmd: str) -> str:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=False).stdout


def interface_mac(target_ip: str) -> bytes | None:
    """MAC of the interface that routes to ``target_ip`` (macOS/Linux), or None."""
    try:
        if sys.platform == "darwin":
            iface = re.search(r"interface:\s*(\S+)", _run("route", "-n", "get", target_ip))
            mac = iface and _MAC.search(_run("networksetup", "-getmacaddress", iface.group(1)))
        elif sys.platform.startswith("linux"):
            dev = re.search(r"\bdev\s+(\S+)", _run("ip", "route", "get", target_ip))
            mac = dev and _MAC.search(Path(f"/sys/class/net/{dev.group(1)}/address").read_text())
        else:
            return None
    except (OSError, subprocess.SubprocessError):
        return None
    if not mac:
        return None
    value = bytes.fromhex(mac.group(1).replace(":", ""))
    return value if value != _PLACEHOLDER_MAC else None


def local_mac(target_ip: str | None = None) -> bytes:
    if target_ip and (mac := interface_mac(target_ip)):
        return mac
    node = uuid.getnode().to_bytes(6, "big")
    if not node[0] & 1 and node != _PLACEHOLDER_MAC:
        return node
    b = bytearray(secrets.token_bytes(6))
    b[0] = (b[0] | 0x02) & 0xFE
    return bytes(b)


def load_or_create(
    path: Path = DEFAULT_PATH,
    host_id: bytes | str | None = None,
    mac: bytes | None = None,
    host_port: int = 55265,
) -> HostIdentity:
    """Load identity, or create one.

    iX100 ScanSnap Home uses host_mac + 0000 as the 8-byte auth key. When no paired ID is known,
    default to that form. # UNVERIFIED: whether scanner enforces this exact key form.
    """
    if path.exists():
        d = json.loads(path.read_text())
        return HostIdentity(bytes.fromhex(d["host_id"]), bytes.fromhex(d["mac"]), d.get("host_port", 55265))
    if isinstance(host_id, str):
        host_id = bytes.fromhex(host_id)
    mac = mac or local_mac()
    ident = HostIdentity(host_id or (mac + b"\0\0"), mac, host_port)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"host_id": ident.host_id.hex(), "mac": ident.mac.hex(), "host_port": ident.host_port}, f, indent=2)
    return ident
