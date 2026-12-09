# Supported models

Which ScanSnap models ScanSnack can talk to. ScanSnack only uses the scanner's network connection, so
models without Wi-Fi cannot be supported. How the supported models speak over Wi-Fi is described in the
[protocol overview](protocol.md).

| Model | Connection | ScanSnack | Notes |
|---|---|---|---|
| ScanSnap iX2500 | Wi-Fi + USB | Not supported | Wi-Fi protocol not examined yet; captures welcome. |
| ScanSnap iX1600 | Wi-Fi + USB | Not supported | Wi-Fi protocol not examined yet; captures welcome. |
| ScanSnap iX1500 | Wi-Fi + USB | Supported | Developed and tested on this model; see the [iX1500 protocol](protocol-ix1500.md). |
| ScanSnap iX1400 | USB | Not supported | USB only; ScanSnack talks to scanners over the network. |
| ScanSnap iX1300 | Wi-Fi + USB | Not supported | Wi-Fi protocol not examined yet; captures welcome. |
| ScanSnap iX500 | Wi-Fi + USB | Supported | Tested on firmware 0U00; needs a one-time Wi-Fi setup with ScanSnap Home, see below. See the [iX500 protocol](protocol-ix500.md). |
| ScanSnap iX100 | Wi-Fi + USB | Supported | Tested on firmware 0V00; scan settings are limited to 300 dpi/auto for now. Needs a one-time Wi-Fi setup with ScanSnap Home, see below. See the [iX100 protocol](protocol-ix100.md). |
| ScanSnap SV600 | USB | Not supported | USB only; ScanSnack talks to scanners over the network. |
| ScanSnap N1800 | Ethernet | Not supported | Network protocol not examined yet. |
| ScanSnap S1500 | USB | Not supported | USB only; ScanSnack talks to scanners over the network. |
| ScanSnap S1300i | USB | Not supported | USB only; ScanSnack talks to scanners over the network. |
| ScanSnap S1300 | USB | Not supported | USB only; ScanSnack talks to scanners over the network. |
| ScanSnap S1100i | USB | Not supported | USB only; ScanSnack talks to scanners over the network. |
| ScanSnap S1100 | USB | Not supported | USB only; ScanSnack talks to scanners over the network. |
| ScanSnap S510 | USB | Not supported | USB only; ScanSnack talks to scanners over the network. |
| ScanSnap S500 | USB | Not supported | USB only; ScanSnack talks to scanners over the network. |
| ScanSnap S300 | USB | Not supported | USB only; ScanSnack talks to scanners over the network. |
| ScanSnap fi-5110EOX | USB | Not supported | USB only; ScanSnack talks to scanners over the network. |
| ScanSnap fi-4110EOX | USB | Not supported | USB only; ScanSnack talks to scanners over the network. |

- **Supported:** implemented and tested on the device.
- **Not supported:** not implemented. For Wi-Fi models this usually means nobody has looked at the
  protocol yet.

Mac editions (for example S1500M) are listed under their base model. The list covers the models known to
us; corrections are welcome.

## iX500

The iX500 speaks an older dialect of the iX1500 protocol and has no touch panel. The app and the command
line (`scansnap ix500`) recognize it on their own. Before ScanSnack can connect:

1. Set up the scanner's Wi-Fi once with ScanSnap Home over USB. Only this setup adds a computer to the
   scanner's list of known hosts; ScanSnack then reuses that registration.
2. ScanSnack sends the scanner's Wi-Fi password, by default the last four digits of the serial number. If
   you changed it, pass it with `scansnap ix500 --password`.

Grayscale is scanned in color and converted on the computer. Details are in the
[iX500 protocol](protocol-ix500.md).

For unattended batches, `scansnap ix500 watch --out <folder>` keeps the scanner connected and writes one
PDF per press of the Scan button (the whole feeder is scanned in one job). `--poll-interval` sets how
often it retries discovery/connection while the scanner is off. This batch mode is experimental until it
has been validated on hardware.

## iX100

The iX100 uses the same `VENS` dialect and the same scan command family as the iX500, but reserves the
scanner through the control channel and is simplex. The app and the command line (`scansnap ix100`)
recognize it on its own; the AirScan bridge is `scansnap ix100 serve`. Before ScanSnack can connect:

1. Add the scanner's Wi-Fi network and this computer once with ScanSnap Home; the client then reuses the
   registered host entry. UNVERIFIED: whether a factory-reset iX100 accepts a new host without ScanSnap
   Home (the capture only covers a scanner that ScanSnap Home had paired).
2. Keep the same network interface: the host key is derived from its MAC address.

Only scans at 300 dpi with automatic page size are verified so far; colour and grayscale (converted on the
computer) are supported. The app therefore greys out the 150 dpi and photo presets and the double-sided
switch, and the AirScan bridge advertises only 300 dpi simplex (verified in Image Capture; pages arrive
upright, without host rotation). The iX100 is simplex, but several sheets
can be fed one after another in one scan: insert the next sheet within about ten seconds of the previous
page. Details are in the [iX100 protocol](protocol-ix100.md).

For unattended batches, `scansnap ix100 watch --out <folder>` keeps the scanner reserved and writes one
PDF per batch. Inserting a sheet starts the batch, further sheets extend it, and the single Scan button
(reported in the C2 status while a scan is running), a pause (`--page-wait`, 20 seconds by default) or
closing the scanner ends it and saves the pages. Pressing Scan while the scanner waits for the next
sheet finishes and saves the batch; pressing it during a page aborts the batch without saving anything,
because the scanner stops that page and a sheet can stay in the feeder. Remove such a sheet before
starting the next batch. A sheet that is already loaded when the command connects to the scanner starts
the batch by itself, so it also works headless. Pages
without colour content are converted to grayscale; `--mode color` and `--mode gray` override the automatic
choice. If the identity file does not exist yet, `--host-id` and `--host-mac` (with optional `--host-port`)
write it from the values of the paired computer. The command is also the engine behind the Home Assistant
app.

On macOS, allow ScanSnack (or the terminal running `scansnap`) access to the local network under
*System Settings → Privacy & Security → Local Network*. Without it the scanner cannot be reached, even
though `ping` works.

## iX1500

Developed and tested on this model. The desktop app and `scansnap` use it with its own session and
profile handling; `scansnap serve` exposes it through eSCL/AirScan. Details are in the
[iX1500 protocol](protocol-ix1500.md).

For unattended batches, `scansnap watch --out <folder>` keeps the session open and writes one PDF per
press of the Scan button (the whole feeder is scanned in one job). `--poll-interval` sets how often it
reconnects while the scanner is off. This batch mode is experimental until it has been validated on
hardware.

## Help with another model

If you own a model that is not supported and can record its network traffic with ScanSnap Home
(Wireshark), please open an issue. Raw captures can contain scanned documents and device identifiers,
so do not attach them publicly; we will agree on a private way.
