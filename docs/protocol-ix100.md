# ScanSnap iX100 Wi-Fi Protocol

> **Summary.** The iX100 speaks the same `VENS` dialect as the iX500: UDP discovery and notifications, a
> TCP control channel for reservation (HCA), and a SCSI tunnel on TCP 53218 for status and scanning. The
> scan sequence uses the same command family as the iX500 (`D5/D8/E9/D4/C2/03/E0/28/D6`), but the
> parameter blocks, the image-info reply and the registration differ. The iX100 is simplex and returns
> each page as a ready-made JPEG.

This is the single source of truth for the iX100 protocol; the [overview](protocol.md) lists the other
models and what they share. Code: `src/scansnap/adapters/ix100/`, on top of the shared
`src/scansnap/adapters/scansnap_wifi/`. Guesses are marked `UNVERIFIED` here and `# UNVERIFIED:` in the
code.

## Sources

| Source | Content | Public |
|---|---|---|
| Capture | ScanSnap Home with an iX100 (firmware `0V00`): discovery, HCA reservation, one colour 300 dpi simplex scan, cleanup | no (it contains the scanned document) |
| Replay | the captured scan frames replayed against the same scanner; the replayed JPEG matched the captured image | no |
| Live tests | this client against the same iX100 on macOS, including three manual-fed pages in one scan session | no |
| Static analysis | iX100 firmware (`apphcad`, `appscad`, `appssad`): frame layout, opcode tables, parameter-block constraints | – (only facts and constants, no code) |

Values below use example addresses and serials. The static analysis was done for interoperability only
(see the [disclaimer](disclaimer.md#how-the-information-was-obtained)).

## Overview

| Channel | Transport | Purpose | Module |
|---|---|---|---|
| Discovery / heartbeat | UDP 52217 (scanner) | discovery, keep-alive | `discovery.py` |
| Control (HCA) | TCP 53219, one connection per command | reserve/release, identity, status | `control.py` |
| Scan (SCA) | TCP 53218 | SCSI tunnel | `scsi.py`, `scanner.py` |
| Button, power off | UDP 55265 (registered host) | notifications | `notify.py` |
| Power on | UDP 53220 (broadcast and registered host) | notification | `notify.py` |

No TLS on the plain ports. Integers are big-endian unless noted; the HCA opcode is little-endian.

## TCP framing

As on the iX500 with `VENS`: client header 32 B (`u32 length | VENS | u32 command | u32 0 | 6 B host MAC
| u16 0 | u32 0 | u32 0`), server header 16 B (`u32 length | VENS | u32 0 | u32 status`), a 16 B greeting
on connect. The extra field that carries the host IP on the iX1500 scan channel is 0 on the iX100.

On the scan channel, a request body is `u32 cdb_len | u32 in_len | u32 out_len | u32 0 | cdb[16] | out`.
The body starts at frame offset 32; a response payload starts at frame offset 40. `status == 0` is GOOD,
`status == 2` is CHECK CONDITION (a SCSI sense follows). This matches the shared `scansnap_wifi.scsi`
channel.

## Discovery (UDP 52217)

The probe is the iX500 layout with tag `VENS`, sequence 0, flag `0x0010`. The reply is 132 B:

| Offset | Content |
|---|---|
| 0 | `VENS` |
| 8 | u16 interface version (6 observed), u16 device type |
| 16 | scanner IP |
| 20, 24 | u32 scan port 53218, u32 control port 53219 |
| 28 | scanner MAC |
| 40 | name, 64 B, e.g. `iX100-AF1HC14505` |
| 104 | model, 16 B, `ScanSnap iX100  ` |
| 120 | IP of the registered host |
| 124 | 8 B host ID of the registered host |

The name carries the serial after the last hyphen; the client uses that when it has no stored host ID.
The reply can carry a non-zero registered host ID while the registered IP is `0.0.0.0`, so the model is
identified from the model string, not from the greeting alone: `VENS` is shared with the iX500.

Heartbeat as on the iX500: three probes about 0.5 s apart every ~30 s; the scanner answers each with
12 B `VENS 8001 0000 0000`.

## Reservation (HCA, TCP 53219)

The iX100 keeps the scanner for one host at a time. Before a scan the client sends HCA opcode `0x11`
(reserve) and after it `0x12` (release). Both use the 8-byte host key that the scanner has registered for
this host; on the iX100 ScanSnap Home uses `host_mac + 0000`.

Frame: `u32 length | VENS | u32 opcode (little-endian) | u32 0 | 8 B host key | u32 0 | u32 0 | payload`.
The reserve payload is 92 B:

| Offset | Content |
|---|---|
| 0 | u32 0 |
| 4 | u32 1 |
| 8 | host IP |
| 12 | u32 host notification port (55265 observed) |
| 16 | 16 B ASCII token (`175134176179` observed) |
| 64 | date: u16 year, u8 month, day, hour, minute, second, 0 (local time) |
| 72 | 8 B host ID |
| 80 | constant `fffff1f0` |

UNVERIFIED: the meaning of the token and the tail constant; the scanner accepts the captured values, and
the generated reserve frame is byte-identical to the captured one when given the same timestamp.

Other HCA opcodes used by the client: `0x13` returns the scanner name (`iX100-AF1HC14505`), `0x30`
returns a status word polled by ScanSnap Home while scanning. The client does not need `0x30` for a scan.

## Scan sequence (TCP 53218)

Verified with one colour, 300 dpi, simplex page on firmware `0V00`; three pages in one session were
confirmed on the live scanner:

| # | Command | in | out | Notes |
|---|---|---|---|---|
| 1 | `d5 00 00 00 08 08` | 8 | 8 | init; reply 48 B |
| 2 | `d8 00 00 00 00 00` | 0 | 0 | start |
| 3 | `e9 00 00 00 00 00 00 20 00 00` | 0 | 32 | window block |
| 4 | `d4 00 00 00 50 00` | 0 | 80 | mode block |
| 5 | `c2 00 00 00 00 00 00 00 20 00` | 32 | 0 | hardware status |
| 6 | `03 00 00 00 12 00` | 18 | 0 | REQUEST SENSE |
| 7 | `e0 00 00 00 00 00` | 0 | 0 | feed; CHECK CONDITION + sense `0x80/0x03` means empty feeder |
| 8 | `28 00 00 02 00 00 30 00 00 00 00 00` | 0x300000 | 0 | READ image |
| 9 | `03 00 00 00 12 00` | 18 | 0 | sense after the image; EOM bit set |
| 10 | `c2 … 20 00` | 32 | 0 | status |
| 11 | `28 00 80 00 00 00 00 00 20 00 00 00` | 32 | 0 | READ INFO |
| 12 | `c2 … 20 00` | 32 | 0 | status poll |

For another sheet, repeat `E0` (step 7) and the read/info steps on the same connection. The live scanner
reports the feeder bit in C2 byte 3 (`0x80` = empty); when a sheet is inserted the bit clears and the next
`E0` feeds it. Live tests scanned three sheets this way.

No reliable end-of-batch signal in byte 18 was observed: with an empty feeder the live scanner kept C2
byte 18 at `0x64`, both before and after a sheet was inserted. The capture showed `0x54` for about 9.3 s
after the page and then `0x53`, but that transition was not reproducible. The client therefore waits up
to 10 s for another sheet (the capture's window) and then ends the session. UNVERIFIED: the meaning of
byte 18 and whether ScanSnap Home waits longer in other modes.

The **Scan button while a job is running** does not send a UDP notice. It is reported in C2 byte 4
bit 0, which reads `0x01` while the button is pressed and clears again; three presses during the
next-sheet wait produced three pulses in a live test. The client polls C2 during the wait and ends the
batch on the rising edge, keeping the page that was already scanned. It also reads C2 right after the
page image and again after READ INFO, before the page is reported, so a press during the page scan
ends the batch after that page. UNVERIFIED: whether the bit is a live button state or a latch that
the status read clears; only a latch would be visible to that read after the page.

The scanner can also stop the job itself: a press during a page is answered with CHECK CONDITION and
sense key `0x3`, asc `0x80`, ascq `0x20` on the next command (confirmed live). The transport stops
at once, so a sheet that was being fed can remain in the feeder; remove it before starting the next
batch, otherwise the next `E0` reports sense `3/80/01` (paper jam). The client treats `3/80/20` as the
user's stop, not as an error: pages that were already reported are kept, and a page whose image was
read completely before the stop is still reported. UNVERIFIED: whether the image of the stopped page
is always complete when its read returns without an error; a stop during the read itself ends the
batch without that page.

The READ reply has CHECK CONDITION status and carries the page. Its payload begins with a short header,
then the JPEG (`FF D8 FF … FF D9`); the client searches for the markers. The captured page was
2592×3656, 300 dpi, three-channel JPEG with comment `PFU ScanSnap #iX100`. The JPEG is already upright:
unlike the iX1500, no 180° host rotation is needed (verified in Image Capture).

Cleanup uses a fresh connection: `C2`, `D8`, then `D6`. No `D6` was observed on the image connection.

### Window block (E9, 32 B)

Captured for 300 dpi, page auto:

```text
012c 012c 0000 2880 0000 a543 05 00 … 00
dpi_x dpi_y width     height    flag
```

The two dpi values and the maximal width/height are big-endian; the same shape as the iX500 block. Only
the captured 300 dpi/auto case is verified. The client sends the captured block byte-for-byte and rejects
other settings instead of guessing.

### Mode block (D4, 80 B)

32 B scan parameters followed by a 19 B window descriptor at offset 32. Captured for 300 dpi/auto:

```text
000101010000c18080d0808080000001000000000000000000000000000000
30 0010 012c 012c 05 81 0d 00 00002880 0000a543 04
```

The descriptor has the iX500 shape (`00 10`, dpi, dpi, 05, 81, quality, padding, width, height, 04) but
the iX100 uses quality `0x0d` at 300 dpi and different flag bytes in the first 32 B. As with E9, only the
captured case is sent; the layout is not parameterized.

### Image info (READ INFO, 32 B)

Captured payload:

```text
00000a20 00002950 00000a20 00000e48 0000 012c 012c 0000 0a20 0000 0e4c
```

`0x0a20` = 2592 (width), `0x0e48` = 3656 (height), `0x012c` = 300 (dpi). Unlike the iX500 layout, the dpi
pair is 2-byte aligned at offsets 18 and 20. The client reads width at 0, a maximum height at 4 (10576),
the page height at 12 and the dpi pair at 18/20. UNVERIFIED: the meaning of the field at 4 and the tail.

## Button and power notices (UDP)

Same 48-byte shape as the iX500: `u32 0x30 | VENS | u32 event | u32 0 | u8 counter at 16`, repeated three
times about 0.5 s apart. Events observed/used: button `0x01`, power off `0x10`, power on `0x21`. The
button notice is only sent while the scanner is idle; a press during a running job appears in C2 byte 4
bit 0 instead (see the scan sequence above).

## Differences from the iX500

| | iX500 | iX100 |
|---|---|---|
| Registration | control `0x11` (96 B, encoded Wi-Fi password) | HCA `0x11` reserve (92 B payload, host key) |
| Scan parameter blocks | derived from dpi/page | captured byte-for-byte; only 300 dpi/auto verified |
| READ INFO | `28 00 00 …` layout with dpi at 16/18 | `28 00 80 …` layout with dpi at 18/20 |
| Duplex | yes | no (simplex) |
| Scan completion | multi-sheet ADF | manual feeder: one sheet per `E0`, host repeats `E0` |
| End of batch | feeder status | feeder empty and no sheet within the host's wait window |

## Open questions

- Parameter blocks for other DPIs, page sizes and grayscale/black & white; whether the 32 B header of D4
  is a fixed device block or derived from the settings.
- Multi-sheet behaviour is verified for three sheets while a sheet is inserted within the wait window;
  UNVERIFIED: how long ScanSnap Home waits, and the meaning of C2 byte 18 (live `0x64`, capture
  `0x54` → `0x53`).
- UNVERIFIED: whether C2 byte 4 bit 0 is the live button state or a latch that the status read clears.
  Both would explain the observed one-poll pulse per press; the client treats any rising edge as a press.
  Only a latch would explain a press made while a page is being scanned being visible in the C2 read
  after the image; if it is a level, that press is lost and the batch ends at the next-sheet wait.
- UNVERIFIED: whether the image of a page stopped by the button is complete when its read returned
  successfully. The client keeps such a page because it cannot tell a short page from a full one.
- Meaning of the image-info fields other than width, height and dpi.
- Meaning of the HCA reserve token and tail constant, and whether the scanner enforces the `mac + 0000`
  host key form. The token is sent as the captured constant; only one scanner was tested, and it is
  UNVERIFIED whether the token is device-specific.
- Whether HCA reserve can register a new host without ScanSnap Home, for example on a factory-reset
  scanner.
- Which HCA status bits `0x30` reports, and whether polling it is required for long scans.
- Error paths beyond an empty feeder (cover open, cancel, reservation denied).
