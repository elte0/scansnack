"""Control channel (TCP 53219) for iX100: reserve (0x11), release (0x12), identity (0x13), status (0x30).

HCA framing is *not* the SCA client-frame format: the request is a 4-byte length followed by a
28-byte HCA header (magic, opcode, key, ...) and an optional payload. Verified against a real
ScanSnap Home Wi-Fi scan capture; see docs/protocol-ix100.md.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import socket
import struct
from dataclasses import dataclass

from . import wire

CONTROL_PORT = 53219
HCA_HEADER_LEN = 28
HCA_OPTION_RESERVE = bytes.fromhex("00061e00")
HCA_TAIL = bytes.fromhex("fffff1f0")
# UNVERIFIED: purpose of this captured constant block. Only one scanner was tested; whether the token is
# device-specific is unknown.
DEFAULT_CLIENT_ID = "175134176179"


class ControlError(Exception):
    def __init__(self, op: int, status: int):
        super().__init__(f"control 0x{op:02x} failed, status {status} (0x{status:08x})")
        self.op = op
        self.status = status


@dataclass(frozen=True)
class HostIdentity:
    """How the host identifies itself to the scanner."""

    host_id: bytes  # 8 bytes, host ID echoed in reserve payload (paired host table entry)
    mac: bytes  # 6 bytes, sent in SCA frame headers; auth key is this MAC + 0000
    host_port: int = 55265  # reported in the reserve payload
    client_id: str = DEFAULT_CLIENT_ID  # 16-byte ASCII field in the reserve payload

    @property
    def auth_key(self) -> bytes:
        """8-byte HCA/SCA auth key: host MAC plus two zero bytes (captured)."""
        return (self.mac + b"\0\0")[:8]


def hca_request(op: int, key: bytes, trailer: bytes = b"", payload: bytes = b"") -> bytes:
    """One HCA request frame: u32 length, magic, opcode, then op-specific body (without length).

    ``trailer`` is the bytes at wire offset 0x18..0x1f (two u32 fields); the 28-byte header ends
    after them. ``payload`` follows at wire offset 0x24.
    """
    if len(key) != 8 or len(trailer) != 8:
        raise ValueError("key and trailer must be 8 bytes")
    body = wire.MAGIC + struct.pack(">II", op, 0) + key + trailer + payload
    return struct.pack(">I", 4 + len(body)) + body


def reserve_body(
    identity: HostIdentity,
    host_ip: str,
    client_id: str | None = None,
    now: dt.datetime | None = None,
) -> bytes:
    """Op 0x11 reserve body (124 B, without the leading u32 length), matching the capture.

    Payload starts 32 bytes into the body. Observed fields (payload-relative):
      +0x00 0, +0x04 1, +0x08 host IP, +0x0c host notification port,
      +0x10 16-byte ASCII token (captured ``175134176179``),
      +0x40 date (yyyy mm dd), +0x44 time (hh mm ss 00),
      +0x48 8-byte host ID, +0x50 constant ``fffff1f0``.
    # UNVERIFIED: the token's meaning (looks like a 12-digit device/PwdCode) and the tail constant;
    # the scanner accepted the captured values.
    """
    now = now or dt.datetime.now()
    body = bytearray(124)
    body[0:4] = wire.MAGIC
    struct.pack_into(">II", body, 4, 0x11, 0)
    body[12:20] = identity.auth_key
    body[28:32] = HCA_OPTION_RESERVE
    payload = memoryview(body)[32:]  # view: writes must land in ``body``
    struct.pack_into(">I", payload, 4, 1)
    payload[8:12] = ipaddress.IPv4Address(host_ip).packed
    struct.pack_into(">I", payload, 12, identity.host_port)
    text = (client_id or identity.client_id).encode("ascii", "ignore")[:16]
    payload[16 : 16 + len(text)] = text
    struct.pack_into(">HBB", payload, 64, now.year, now.month, now.day)
    struct.pack_into(">BBBB", payload, 68, now.hour, now.minute, now.second, 0)
    payload[72:80] = (identity.host_id + b"\0" * 8)[:8]
    payload[80:84] = HCA_TAIL
    return bytes(body)


def release_body(identity: HostIdentity) -> bytes:
    """Op 0x12 release body (28 B, without leading length), matching the capture."""
    body = bytearray(28)
    body[0:4] = wire.MAGIC
    struct.pack_into(">II", body, 4, 0x12, 0)
    body[12:20] = identity.auth_key
    struct.pack_into(">I", body, 20, 1)
    struct.pack_into(">I", body, 24, 0)
    return bytes(body)


def simple_body(op: int, identity: HostIdentity) -> bytes:
    """Minimal HCA body for commands without a payload (identity/status queries)."""
    return wire.MAGIC + struct.pack(">II", op, 0) + identity.auth_key + bytes(8)


class Control:
    def __init__(self, ip: str, identity: HostIdentity, port: int = CONTROL_PORT, timeout: float = 10.0):
        self.ip, self.port, self.identity, self.timeout = ip, port, identity, timeout

    def _call(self, body: bytes) -> bytes:
        with socket.create_connection((self.ip, self.port), timeout=self.timeout) as s:
            greeting = wire.read_frame(s)
            if len(greeting) != wire.SERVER_HEADER_LEN:
                raise wire.ProtocolError("unexpected greeting")
            frame = struct.pack(">I", 4 + len(body)) + body
            wire.trace(f"-> hca {body[4:8].hex()}", frame)
            s.sendall(frame)
            return wire.read_frame(s)

    def local_ip(self) -> str:
        with socket.create_connection((self.ip, self.port), timeout=self.timeout) as s:
            return s.getsockname()[0]

    def reserve(
        self,
        host_ip: str,
        client_id: str | None = None,
        now: dt.datetime | None = None,
    ) -> None:
        frame = self._call(reserve_body(self.identity, host_ip, client_id, now))
        if len(frame) < 12:
            raise wire.ProtocolError(f"short reserve reply {frame.hex()}")
        status = struct.unpack_from(">i", frame, 8)[0]
        if status != 0:
            raise ControlError(0x11, status)

    def release(self) -> None:
        frame = self._call(release_body(self.identity))
        if len(frame) < 12:
            raise wire.ProtocolError(f"short release reply {frame.hex()}")
        status = struct.unpack_from(">i", frame, 8)[0]
        if status != 0:
            raise ControlError(0x12, status)

    def device_name(self) -> str:
        """Op 0x13 identity query, best-effort decode (capture shows ASCII name in the payload)."""
        frame = self._call(simple_body(0x13, self.identity))
        for off in (16, 32):
            chunk = frame[off:] if off < len(frame) else b""
            name = chunk.split(b"\0", 1)[0]
            if name.startswith((b"iX", b"ScanSnap")):
                return name.decode("ascii", "replace")
        return frame[16:].split(b"\0", 1)[0].decode("ascii", "replace").strip()

    def status(self) -> bytes:
        """Op 0x30 status poll. Returns the response payload after the 16-byte HCA response header."""
        frame = self._call(simple_body(0x30, self.identity))
        return frame[16:] if len(frame) > 16 else b""
