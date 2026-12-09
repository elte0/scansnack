"""``scansnap ix100 …``: discovery, device info, single scans and button scans for the iX100."""

from __future__ import annotations

import argparse
import datetime as dt
import queue
import sys
from collections.abc import Iterable
from pathlib import Path

from ..adapters.ix100 import wire
from ..adapters.ix100.control import ControlError
from ..adapters.ix100.device import Device
from ..adapters.ix100.discovery import discover
from ..adapters.ix100.identity import DEFAULT_PATH, local_mac
from ..core.errors import NoPaper
from ..core.model import ScanSettings, Sheet

VERIFIED_DPI = 300


def _resolve_ip(args: argparse.Namespace) -> str:
    if args.ip:
        return args.ip
    found = discover(local_mac())
    if not found:
        sys.exit("No iX100 found. Specify it with --ip.")
    return found[0].ip


def _save(sheets: Iterable[Sheet], out: Path) -> int:
    n = 0
    for n, sheet in enumerate(sheets, 1):
        out.mkdir(parents=True, exist_ok=True)
        (out / f"page{n:03d}_front.jpg").write_bytes(sheet.front)
        print(f"Sheet {n}: {sheet.info}", flush=True)
    return n


def _scan_dir(base: Path) -> Path:
    return base / dt.datetime.now().strftime("%Y-%m-%d_%H.%M.%S")


def main(argv: list[str]) -> None:
    p = argparse.ArgumentParser(prog="scansnap ix100")
    p.add_argument("--ip", help="IP of the scanner (otherwise discovery)")
    p.add_argument("--identity", type=Path, default=DEFAULT_PATH)
    p.add_argument("--debug", action="store_true", help="all frames as hex on stderr")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("discover")
    sub.add_parser("info", help="model, firmware, identity and paper state")
    sc = sub.add_parser("scan", help="scan the sheet in the manual feeder")
    ls = sub.add_parser("listen", help="scan on every press of the scanner's Scan button")
    for q in (sc, ls):
        q.add_argument("--mode", choices=["gray", "color"], default="color")
        q.add_argument(
            "--dpi",
            type=int,
            choices=[VERIFIED_DPI],
            default=VERIFIED_DPI,
            help="scan resolution (only 300 dpi has been verified)",
        )
        q.add_argument("--out", type=Path, default=Path("scans"))
        q.add_argument("--no-crop", action="store_true", help="whole scan area instead of cropping to the paper")
    args = p.parse_args(argv)
    if args.debug:
        from ..adapters.scansnap_wifi import wire as shared_wire

        shared_wire.DEBUG = True

    if args.cmd == "discover":
        for s in discover(local_mac(), target=args.ip or "255.255.255.255"):
            print(f"{s.ip}\t{s.model}\t{s.name}\tpaired_host={s.paired_host_id} ({s.paired_ip})")
        return

    ip = _resolve_ip(args)
    device = Device(ip, args.identity, rotate=True, crop=not args.no_crop)
    if args.cmd == "info":
        try:
            device.connect()
            assert device.ident is not None
            print(f"Host ID: {device.ident.host_id.hex()}  key: {device.ident.auth_key.hex()}")
            print(f"Inquiry: {device.inquiry}")
            for name, value in device.diagnostics().fields.items():
                print(f"{name}: {value}")
        except (OSError, wire.ProtocolError, ControlError) as e:
            sys.exit(f"iX100 not reachable: {e}")
        finally:
            device.disconnect()
        return

    settings = ScanSettings(args.mode, args.dpi, False)
    presses: queue.Queue[None] = queue.Queue()
    device.on_button = lambda: presses.put(None)
    try:
        if args.cmd == "scan":
            out = _scan_dir(args.out)
            print(f"{_save(device.scan(settings), out)} sheet(s) → {out}", file=sys.stderr)
            return
        device.connect()
        print('Ready: press "Scan" on the scanner (Ctrl+C quits).', file=sys.stderr)
        while True:
            try:
                presses.get(timeout=30)
            except queue.Empty:
                try:
                    device.connect()
                except (OSError, wire.ProtocolError, ControlError) as e:
                    print(f"Reconnecting failed: {e}", file=sys.stderr)
                continue
            out = _scan_dir(args.out)
            try:
                print(f"{_save(device.scan(settings), out)} sheet(s) → {out}", file=sys.stderr)
            except NoPaper:
                print("No paper in the feeder.", file=sys.stderr)
            except (OSError, wire.ProtocolError, ControlError) as e:
                print(f"Scan failed: {e}", file=sys.stderr)
    except NoPaper:
        sys.exit("No paper in the feeder.")
    except KeyboardInterrupt:
        pass
    finally:
        device.disconnect()
