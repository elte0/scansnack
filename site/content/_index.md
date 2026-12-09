---
title: "ScanSnack"
---

ScanSnack lets you use a **ScanSnap iX1500, iX500 or iX100** document scanner over Wi-Fi without ScanSnap Home
(see the [list of models](models.md)). The project has three parts:

- **[The ScanSnack app](app.md)** – a small desktop app for macOS, Windows and Linux that scans, saves
  every scan as a PDF and lets you tidy up the pages afterwards. [Download it here](app.md#download).
- **[The AirScan bridge](airscan.md)** – makes the scanner show up in *Image Capture* and *Preview* on
  the Mac, so you can scan from the macOS scan dialog without a driver.
- **[The protocol write-ups](protocol.md)** – an independent description of the proprietary Wi-Fi
  protocol of the iX1500, the iX500 and the iX100, reverse-engineered for interoperability: channels, frame
  layouts, sequences, device states and open questions.

{{< screenshot name="main" alt="ScanSnack main window" >}}

Everything in the protocol write-ups was observed on the network, tested against a real device or, for
some iX500 constants, read from ScanSnap Home for interoperability.
Anything not confirmed is listed as an open question. Raw captures are not published because they may
contain private data. The source code is on [GitHub](https://github.com/elte0/scansnack) under the MIT
license; see also the [disclaimer](disclaimer.md) on reverse engineering and trademarks.
