# SDR Server plugin: user guide

SDR Server lets SDR software on another computer (SDR++, SDR#, GQRX, GNU Radio) use the Meshpoint's
RTL-SDR dongle as if it were plugged in locally. It appears as the **SDR Server** tab on the Meshpoint
RTL-SDR page; its plugin id is `rtltcp` (version 0.1.0). It is experimental.

SDR Server was created to work with the **listening-post MCP server**: it gives listening-post a remote
RTL-SDR to receive through, served from the Meshpoint at the antenna.

## Contents

- [Overview](#overview)
- [What you need](#what-you-need)
- [A tour of the tab](#a-tour-of-the-tab)
- [Who can connect](#who-can-connect)
- [Connecting your SDR software](#connecting-your-sdr-software)
- [The spectrum waterfall](#the-spectrum-waterfall)
- [Antenna power (not supported)](#antenna-power-bias-tee)
- [Unattended serving and sharing the dongle](#unattended-serving-and-sharing-the-dongle)
- [Troubleshooting](#troubleshooting)
- [Reference](#reference)

## Overview

The Meshpoint sits where the antenna is: on a roof, a mast or in a shed. SDR Server streams the dongle's
raw I/Q samples over the network, so you can tune, listen and record from your desk with the SDR program
you already use, or hand the dongle to listening-post.

What you get:

- **Remote I/Q** in the standard `rtl_tcp` protocol, which almost every SDR program can connect to.
- **A choice of who can connect**: this device only (through an SSH tunnel), your Tailscale network, or
  anyone on the local network.
- **A live spectrum waterfall** on the tab, covering the full bandwidth your SDR program has set, with
  frequency labels that follow every retune.
- **Antenna power (bias tee)** is not supported — power an LNA or active antenna externally (see below).
- **Idle stop**, so a forgotten server releases the dongle after 10 minutes.

`rtl_tcp` has no password and no encryption. Where the server listens is the only protection, so read
[Who can connect](#who-can-connect) before choosing anything wider than the default.

### How it works

The plugin runs `rtl_tcp` from the `rtl-sdr` package, listening only on a private port inside the
device. The plugin itself is `rtl_tcp`'s one client. It relays between `rtl_tcp` and your SDR program on
the address you chose, passing your program's commands up and the I/Q stream down. Along the way it notes
every frequency and sample-rate change, takes short samples of the stream for the tab's waterfall, and
blocks a client's bias-tee command so antenna power is never switched on.

```mermaid
flowchart LR
    client["SDR program or listening-post<br/>on your computer"]
    subgraph meshpoint["Meshpoint"]
        relay["SDR Server relay<br/>listens on your choice<br/>tracks every retune"]
        rtl["rtl_tcp<br/>private port, 127.0.0.1 only"]
        dongle["Dongle<br/>RTL-SDR on USB"]
    end
    tab["Tab waterfall<br/>FFT in your browser"]
    client <-- "SSH tunnel, Tailscale or LAN" --> relay
    relay <--> rtl
    rtl <--> dongle
    relay -- "I/Q samples" --> tab
```

Only the relay is reachable from outside; `rtl_tcp` and the dongle stay private to the device, and the
waterfall's samples go to your browser.

## What you need

You need an RTL2832U-based dongle, the `rtl-sdr` package, the RTL-SDR host plugin, and an SDR program
(or listening-post) on the computer you will listen from.

| Item | Detail |
| --- | --- |
| Dongle | Any RTL2832U dongle the rtl-sdr library drives: generic RTL2832U/RTL2838 sticks, NooElec NESDR, RTL-SDR Blog V3 and V4, with R820T/R820T2, R828D, E4000, FC0012/FC0013 or FC2580 tuners. Tested with an RTL-SDR Blog V4 |
| Not supported | Other SDR families (Airspy, HackRF, SDRplay, PlutoSDR): `rtl_tcp` cannot drive them |
| Package | `rtl-sdr`, which provides `rtl_tcp`. The Blog V4 needs rtl-sdr 2.x |
| Host plugin | **RTL-SDR**, installed and enabled first. SDR Server adds a tab to its page |
| Network | Enough bandwidth for the stream: about 16 Mbit/s at 1.024 MS/s and 38 Mbit/s at 2.4 MS/s |
| Client | An SDR program that speaks `rtl_tcp` (SDR++, GQRX, SDR#, GNU Radio osmosdr, CubicSDR), or listening-post |
| Optional | Tailscale on the Meshpoint and your computer, for the Tailscale option |

### Install and enable

1. In the Meshpoint dashboard, open the plugin catalog and install **RTL-SDR**, then **rtltcp**. Both are
   marked experimental.
2. Enable both and let Meshpoint restart.
3. On the device, run `sudo apt install rtl-sdr` if it is not installed already.
4. Plug in the dongle, open the **RTL-SDR** page and choose the **SDR Server** tab. The Dongle line should
   name your dongle.

Starting and stopping the server and changing its settings need an administrator login. Viewing the tab,
including the waterfall, does not.

## A tour of the tab

The tab has four panels, top to bottom: the server controls, the spectrum waterfall, how to connect, and
connected clients.

### Server controls

| Item | What it does |
| --- | --- |
| Status dot and line | Green while serving. The line reads `idle`, `serving on <address>:<port> -- <who can connect> -- tuned <MHz>`, `busy -- the dongle is in use by …`, or `stopped -- <reason>` |
| Who can connect | **This device only (SSH tunnel)**, **My Tailscale network** (shows the Tailscale address, or that Tailscale is not running), or **Anyone on the local network** (asks you to confirm). Locked while the server runs |
| Keep running | Off: the server stops after 10 idle minutes. On: it serves until you press Stop |
| Start server / Stop | Admin only. Start is greyed out while another receiver holds the dongle |
| Dongle line | The dongle found on USB, and how many |
| Warning | Shown in amber while **Anyone on the local network** is selected |

### Spectrum

A scrolling waterfall of what the server is receiving, with the centre frequency, sample rate and
resolution above it and MHz labels below. See [The spectrum waterfall](#the-spectrum-waterfall).

### How to connect

Ready-to-copy settings for SDR++, GQRX/GNU Radio and SDR#, written for the option you chose: an SSH tunnel
command for this device only, the Tailscale address, or the device's network address. It also lists the
starting frequency, sample rate, gain and ppm, and the network load at that rate.

### Connected clients

The connected client's address and how long it has been connected. Only one client can connect at a time.

## Who can connect

Pick the narrowest option that works for you: anyone who can reach the server can listen through the
dongle, retune it, and change its gain and sample rate.

| Option | Listens on | Who can connect | Login and encryption |
| --- | --- | --- | --- |
| This device only (default) | 127.0.0.1 | Only programs on the Meshpoint itself; you reach it through an SSH tunnel | From SSH: your device login, encrypted |
| My Tailscale network | The device's Tailscale address (100.x.y.z) | Devices signed in to your tailnet | From Tailscale: tailnet membership, encrypted |
| Anyone on the local network | Every address (0.0.0.0) | Anyone who can reach the device, including anything port-forwarded to it | None |

Things to know:

- The choice can only change while the server is stopped, so a running server never widens its exposure.
- It is saved as `plugins.rtltcp.bind` and kept across restarts. A value that is not one of the three falls
  back to this device only.
- The Tailscale address is read when the server starts. If Tailscale is down then, Start fails with
  `Tailscale is not running on this device` rather than falling back to a wider option.
- Never port-forward the server's port on your router. Use Tailscale or SSH to reach it from outside your
  home.

## Connecting your SDR software

Connect your SDR program to an address and port (1234 by default), using the route that matches your
**Who can connect** choice. The How to connect panel on the tab shows the exact values.

### Step 1: reach the server

**This device only, through an SSH tunnel.** On your computer, run this and leave it open while you
listen:

```
ssh -N -L 1234:127.0.0.1:1234 <user>@<meshpoint address>
```

Then connect your SDR program to `localhost:1234`. On Windows, the same command works in PowerShell; in
PuTTY, add a tunnel with source port 1234 and destination `127.0.0.1:1234`.

**My Tailscale network.** Sign your computer in to the same tailnet, then connect to the Meshpoint's
Tailscale address, shown on the tab, for example `100.101.102.103:1234`.

**Anyone on the local network.** Connect to the Meshpoint's LAN address, for example `192.168.1.50:1234`.

### Step 2: set up your program

| Program | Source | Address |
| --- | --- | --- |
| SDR++ | **RTL-TCP** | Host and port in the source settings |
| GQRX | Device string | `rtl_tcp=<host>:1234` |
| GNU Radio (osmocom source) | Device arguments | `rtl_tcp=<host>:1234` |
| SDR# | **RTL-SDR (TCP)** | Host and port in the source settings |
| CubicSDR, SoapySDR apps | **rtl_tcp** via SoapyRTLTCP | `<host>:1234` |
| listening-post MCP server | Its rtl_tcp server setting (see listening-post's own setup) | `<host>:1234` |

Press play in your program. On the tab, the client appears under Connected clients and the status line
shows the frequency it tuned.

### What the client controls

Your program sets frequency, sample rate, gain, ppm correction and AGC, just as with a local dongle. The
plugin's settings only give `rtl_tcp` its starting values: 100 MHz, 1.024 MS/s, automatic gain and 0 ppm
unless you change them in `local.yaml`.

### Choosing a sample rate

Each sample is 2 bytes, so the stream is 16 bits per sample per second.

| Sample rate | Width shown | Network load |
| --- | --- | --- |
| 0.25 MS/s | 0.25 MHz | 4 Mbit/s |
| 1.024 MS/s | 1.024 MHz | 16 Mbit/s |
| 2.048 MS/s | 2.048 MHz | 33 Mbit/s |
| 2.4 MS/s | 2.4 MHz | 38 Mbit/s |
| 3.2 MS/s | 3.2 MHz | 51 Mbit/s (may drop samples) |

On Wi-Fi or a remote Tailscale link, start at 1.024 MS/s. If the link is too slow, samples are dropped and
audio stutters; pick a lower rate. Valid rates are 225001 to 300000 and 900001 to 3200000 samples per
second.

## The spectrum waterfall

The Spectrum panel shows everything the server is receiving, across the full width set by the sample rate,
and relabels itself whenever your SDR program retunes.

- **Width.** The waterfall spans the sample rate: 1.024 MHz at 1.024 MS/s, 2.4 MHz at 2.4 MS/s. The centre
  is the tuned frequency.
- **Labels.** Five MHz labels run along the bottom, low edge to high edge. The line above gives the centre
  frequency, sample rate, width and the kHz per column.
- **Retunes.** When your program changes frequency or sample rate, the labels update and a white line
  marked `retuned: <MHz>, <rate>` is drawn across the waterfall. Rows below that line belong to the old
  tuning.
- **With or without a client.** It works as soon as the server starts, showing the starting frequency,
  even with no SDR program connected.
- **Colours.** Black and blue are the noise floor; green, yellow, orange and white are progressively
  stronger signals, over a 45 dB range. The colours follow the noise floor over the first few rows, so a
  gain change settles in a second or two.

### What it is, and is not

Each row is a 1024-point FFT, four averaged, from a short sample of the stream, about 8 rows a second. It is
a monitor, not a measurement: brief signals between samples can be missed, and levels are relative, not
calibrated dBm.

The tab samples the stream only while it is open, and the FFT runs in your browser, so watching it puts
almost no load on the Meshpoint.

### Reading it

| What you see | Usually means |
| --- | --- |
| A bright spike in the exact centre | The dongle's DC offset. Normal for RTL-SDRs; offset-tune your program to move off it |
| A mirror image of a strong signal | Image from the I/Q imbalance. Normal for strong signals |
| Short dashes | Packet bursts, such as LoRa, pagers or telemetry |
| A steady vertical line | A carrier: a broadcast station, a beacon or a local oscillator |
| Edges darker than the middle | The dongle's filter roll-off at the edges of the band |

## Antenna power (bias tee)

Antenna power (bias tee) is **not supported** by the SDR Server. The server never starts `rtl_tcp` with
`-T`, and the relay drops a connected SDR program's bias-tee command before it reaches `rtl_tcp`, so the
antenna connector is never powered from here.

Antenna power is outside the scope of this LoRa-band receiver. Power an LNA or an active antenna from an
external bias-tee injector instead.

## Unattended serving and sharing the dongle

By default the server stops itself after 10 minutes with no client connected and nobody watching the tab;
tick **Keep running** to serve until you press Stop. For a listening-post setup that should always be
reachable, turn Keep running on.

| Keep running | The server stops when |
| --- | --- |
| Off (default) | You press Stop, or 10 minutes pass with no client and no open tab, checked every 30 seconds |
| On | You press Stop, `rtl_tcp` exits, or Meshpoint restarts |

The setting is saved as `plugins.rtltcp.keep_running`. It takes effect at once, even while the server
runs. It does not start the server after a reboot: press Start again.

### Sharing the dongle

One dongle serves one receiver at a time. While SDR Server runs, LoRa Scan and the other RTL-SDR tabs
cannot start, and their status names SDR Server as the holder. While another receiver runs, SDR Server's
Start is greyed out and its status says which one has the dongle.

Stop releases the dongle at once. If `rtl_tcp` dies on its own, for example because the dongle was
unplugged, the plugin notices, releases the dongle and shows the reason in the status line.

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| `rtl_tcp not found on PATH` | The `rtl-sdr` package is missing | `sudo apt install rtl-sdr` on the device |
| `busy -- the dongle is in use by …` | Another receiver holds the dongle | Stop it on its own tab |
| `Dongle: no RTL-SDR found on USB` | Dongle unplugged, or not an RTL2832U | Replug it; check `lsusb` on the device |
| Start fails: `Tailscale is not running on this device` | Tailscale option chosen while Tailscale is down | `sudo tailscale up` on the device |
| Start fails: `could not listen on …: Address already in use` | Something else is using the port | Stop it, or set another `port` in `local.yaml` |
| `rtl_tcp did not start` with a USB error | Another program outside Meshpoint has the dongle, or the kernel DVB driver claimed it | `pgrep -a rtl_` on the device; blacklist `dvb_usb_rtl28xxu` |
| SDR program: connection refused | Wrong address for your **Who can connect** choice, server stopped, or SSH tunnel not open | Check the How to connect panel; keep the `ssh -N -L` command running |
| SDR program connects, then drops at once | Another client is already connected; only one at a time | Disconnect the other client (see Connected clients) |
| Audio stutters, waterfall in your program skips | Network too slow for the sample rate | Lower the sample rate; use wired Ethernet |
| Tab waterfall says `Waiting for data...` | Server just started, or the browser lost the connection | Wait a few seconds; reload the page |
| Server stopped by itself | Idle stop after 10 minutes, or `rtl_tcp` exited | Tick **Keep running**; read the reason in the status line |

To see what the plugin logged, run `sudo journalctl -u meshpoint | grep -i rtltcp` on the device.

## Reference

### Settings

Set under `plugins.rtltcp` in `config/local.yaml`. The tab saves `bind` and `keep_running` for you; the
others take effect at the next restart. An invalid value is ignored, with a warning in the log, and its
default used.

```yaml
plugins:
  rtltcp:
    bind: localhost          # localhost | tailscale | all
    port: 1234               # 1024-65535
    sample_rate: 1024000     # 225001-300000 or 900001-3200000
    gain_db: 30              # 0-60; omit for automatic gain
    ppm: 0                   # -200 to 200
    frequency_mhz: 100       # starting frequency, 24-1766
    keep_running: false
```

### HTTP API

All routes are under `/api/rtltcp` and need a dashboard login; the ones marked admin need an administrator.
Setting changes are recorded in the audit log.

| Route | Purpose |
| --- | --- |
| `GET /status` | Running state, address, tuning, dongle, Tailscale address, clients, last error |
| `GET /iq?since=N` | Waterfall data: I/Q snapshots newer than sequence N, each with the tuning it was taken at |
| `POST /start` (admin) | Start the server |
| `POST /stop` (admin) | Stop and release the dongle |
| `PUT /bind` (admin) | `{"bind": "localhost" \| "tailscale" \| "all"}`; refused while running |
| `PUT /keep-running` (admin) | `{"keep_running": true \| false}` |

### Limits

| Item | Value |
| --- | --- |
| Clients at a time | 1 |
| Idle stop | 10 minutes, without Keep running |
| Stream | Unsigned 8-bit I and Q, 16 bits per sample |
| Frequency range | 24 to 1766 MHz (tuner-dependent) |
| Waterfall | 1024-point FFT, about 8 rows a second, only while the tab is open |
| Slow client | Past 4 MB of backlog, data for that client is dropped rather than queued |
