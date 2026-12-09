"""``scansnap ix100 …``: discovery, device info, single scans and button scans for the iX100."""

from __future__ import annotations

import argparse
import datetime as dt
import queue
import sys
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from ..adapters.ix100 import wire
from ..adapters.ix100.control import ControlError
from ..adapters.ix100.device import Device
from ..adapters.ix100.discovery import discover, local_ip_for
from ..adapters.ix100.identity import DEFAULT_PATH, load_or_create, local_mac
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


def _wait_for_identity(path: Path) -> None:
    while not path.exists():
        print(
            f"Waiting for the paired-host identity at {path}.\n"
            "Copy ix100.json from the computer that ScanSnap Home paired with the scanner "
            "(including that computer's MAC address).",
            file=sys.stderr,
            flush=True,
        )
        time.sleep(10)


def _watch_ip(args: argparse.Namespace) -> str:
    if args.ip:
        return args.ip
    offline = False
    interval = max(1.0, float(args.poll_interval))
    while True:
        try:
            found = discover(local_mac(), timeout=2.0)
        except OSError as e:
            if not offline:
                print(f"Discovery failed: {e}; retrying.", file=sys.stderr, flush=True)
                offline = True
            found = []
        if found:
            scanner = found[0]
            print(f"Found {scanner.name} ({scanner.model}) at {scanner.ip}.", file=sys.stderr, flush=True)
            return scanner.ip
        if not offline:
            print("No iX100 found; retrying (Ctrl+C quits).", file=sys.stderr, flush=True)
            offline = True
        time.sleep(interval)


def write_identity(args: argparse.Namespace) -> None:
    """Write the identity file from ``--host-id``/``--host-mac`` if the file does not exist yet."""
    if not (args.host_id or args.host_mac):
        return
    if not (args.host_id and args.host_mac):
        sys.exit("--host-id and --host-mac must be given together.")
    try:
        host_id = bytes.fromhex(args.host_id)
        mac = bytes.fromhex(args.host_mac)
    except ValueError:
        sys.exit("--host-id and --host-mac must be hexadecimal.")
    if len(host_id) != 8 or len(mac) != 6:
        sys.exit("--host-id must be 8 bytes and --host-mac 6 bytes.")
    if not args.identity.exists():
        load_or_create(args.identity, host_id, mac, args.host_port)
        print(f"Wrote the paired-host identity to {args.identity}.", file=sys.stderr, flush=True)


def _watch(args: argparse.Namespace) -> None:
    """One PDF per batch; paper insertion or the Scan button starts it."""
    import signal

    from .ix100_watch import BatchRunner

    write_identity(args)
    if args.require_identity:
        _wait_for_identity(args.identity)
    ip = _watch_ip(args)
    # The scanner is always asked for color; "auto" converts pages without color content to gray.
    settings = ScanSettings("color" if args.mode in ("auto", "color") else "gray", VERIFIED_DPI, False)
    device = Device(ip, args.identity, crop=not args.no_crop)
    runner = BatchRunner(
        device,
        args.out,
        settings,
        detect_color=args.mode == "auto",
        page_wait=args.page_wait,
        reconnect_wait=args.poll_interval,
        once=args.once,
    )
    device.on_button = runner.press
    device.on_power_off = runner.power_off

    def _quit(signum: int, frame: Any) -> None:
        runner.quit()

    previous: dict[int, Any] = {}
    for sig in (signal.SIGINT, signal.SIGTERM):
        previous[sig] = signal.signal(sig, _quit)
    try:
        runner.run()
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        device.disconnect()


def _serve(args: argparse.Namespace, ip: str) -> None:
    """eSCL/AirScan bridge for the iX100; the capabilities come from the iX100 adapter."""
    import contextlib
    import uuid

    from ..adapters.escl.bonjour import Advertisement
    from ..adapters.escl.server import EsclService, make_server

    info = next(iter(discover(local_mac(ip), target=ip, timeout=2.0)), None)
    model = info.model if info else "ScanSnap iX100"
    serial = info.serial if info else ""
    name = args.name or model
    # Stable across restarts so that macOS recognizes the scanner again.
    escl_uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"scansnap-bridge:ix100:{serial or ip}"))
    my_ip = local_ip_for(ip)
    device = Device(ip, args.identity, crop=not args.no_crop)
    service = EsclService(device, make_and_model=model, serial=serial, uuid=escl_uuid, caps=device.capabilities)
    server = make_server(service, port=args.port)
    print(f"eSCL: http://{my_ip}:{args.port}/eSCL/ScannerCapabilities ({name}, Scanner {ip})", file=sys.stderr)
    with contextlib.ExitStack() as stack:
        if not args.no_bonjour:
            stack.enter_context(Advertisement(name, my_ip, args.port, escl_uuid, duplex=device.capabilities.duplex))
            print(f"Bonjour: {name} (_uscan._tcp)", file=sys.stderr)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()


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
    wt = sub.add_parser("watch", help="one PDF per manual-feed batch, started by paper or Scan")
    wt.add_argument("--out", type=Path, default=Path("scans"))
    wt.add_argument("--mode", choices=["auto", "color", "gray"], default="auto")
    wt.add_argument("--page-wait", type=float, default=20.0, help="seconds to wait for the next sheet")
    wt.add_argument(
        "--poll-interval",
        type=float,
        default=5.0,
        help="seconds between discovery/connection attempts while the scanner is unreachable",
    )
    wt.add_argument("--once", action="store_true", help="scan one batch and exit")
    wt.add_argument("--require-identity", action="store_true", help="wait for the identity file")
    wt.add_argument("--host-id", help="paired host ID (hex) to write when the identity file is missing")
    wt.add_argument("--host-mac", help="paired host MAC (hex) to write when the identity file is missing")
    wt.add_argument("--host-port", type=int, default=55265, help="UDP port for scanner notifications")
    wt.add_argument("--no-crop", action="store_true", help="whole scan area instead of cropping to the paper")
    sv = sub.add_parser("serve", help="eSCL/AirScan server with Bonjour advertisement")
    sv.add_argument("--port", type=int, default=8090)
    sv.add_argument("--name", help="name in the scan dialog (default: model reported by the scanner)")
    sv.add_argument("--no-bonjour", action="store_true")
    sv.add_argument("--no-crop", action="store_true", help="whole scan area instead of cropping to the paper")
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

    if args.cmd == "watch":
        return _watch(args)

    if args.cmd == "discover":
        for s in discover(local_mac(), target=args.ip or "255.255.255.255"):
            print(f"{s.ip}\t{s.model}\t{s.name}\tpaired_host={s.paired_host_id} ({s.paired_ip})")
        return

    ip = _resolve_ip(args)
    if args.cmd == "serve":
        return _serve(args, ip)
    device = Device(ip, args.identity, crop=not args.no_crop)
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
