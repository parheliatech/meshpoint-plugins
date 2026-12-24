# SDR Server (rtltcp)

For a step-by-step guide to using the plugin, see [docs/USER_GUIDE.md](docs/USER_GUIDE.md).

Experimental Meshpoint receiver plugin. Runs `rtl_tcp`, the I/Q server from the rtl-sdr package, so SDR
software on another computer (SDR++, GQRX, SDR#, GNU Radio) can use this device's RTL-SDR as if it were
plugged in locally. Install and enable the `rtlsdr` host page as well; this plugin adds an **SDR Server** tab
to it. Restart after enabling.

Required command: `rtl_tcp` (Debian/Raspberry Pi OS package `rtl-sdr`). Setup does not run automatically.

## Who can connect

`rtl_tcp` has **no password and no encryption**. Anyone who can reach its port can listen through the
dongle, retune it, and change its gain and sample rate. So the tab lets you choose where it listens:

| Setting | Listens on | Who can connect |
|---|---|---|
| This device only (default) | 127.0.0.1 | Only programs on this device. Use an SSH tunnel from your computer: `ssh -N -L 1234:127.0.0.1:1234 <user>@<this device>`, then connect to `localhost:1234`. SSH supplies the login and the encryption. |
| My Tailscale network | this device's Tailscale address (100.x.y.z) | Devices signed in to your tailnet. Tailscale encrypts the link. Needs Tailscale running here; the address is read from `tailscale0` when the server starts. |
| Anyone on the local network | 0.0.0.0 | Anyone who can reach this device. The tab asks for confirmation and shows a warning while this is selected. |

The choice is saved as `plugins.rtltcp.bind` (`localhost`, `tailscale` or `all`). It can only change
while the server is stopped. An invalid configured value falls back to `localhost`.

## Which dongles

Any RTL2832U dongle that the rtl-sdr library drives: generic RTL2838/RTL2832U sticks, NooElec NESDR,
RTL-SDR Blog V3 and V4, with R820T/R820T2, R828D, E4000, FC0012/FC0013 or FC2580 tuners. The Blog V4
needs a recent rtl-sdr library (2.x prints "RTL-SDR Blog V4 Detected"). Not other SDR families
(Airspy, HackRF, SDRplay, PlutoSDR): rtl_tcp cannot drive them. rtl_tcp opens the first dongle
(device 0); the tab shows which one was found.

## Antenna power (bias tee)

Antenna power (bias tee) is **not supported**. The SDR Server never passes `rtl_tcp -T`, and a connected
client's bias-tee command is dropped by the relay before it reaches `rtl_tcp`, so the antenna connector
is never powered from here. Antenna power is outside the scope of this LoRa-band receiver; power an LNA
or active antenna from an external injector instead.

## Spectrum waterfall

The tab shows a waterfall of everything the server is receiving: the full bandwidth set by the sample
rate (1.024 MHz wide at 1.024 MS/s), labelled in MHz. When your SDR program retunes or changes the
sample rate, the labels follow and a line marks the change on the waterfall. It works with or without a
client connected.

How: `rtl_tcp` streams to only one client, so it listens privately on 127.0.0.1 and the plugin is its
client. The plugin serves your SDR program on the address chosen above, passes its commands through
(noting frequency and sample-rate changes), and samples the stream for the tab a few times a second,
only while the tab is open. The FFT runs in your browser, not on the device. The same relay also drops
a client's bias-tee command, so antenna power is never switched on.

## Using it

Press **Start server**. The tab shows the address to use and the connected client (one at a time).
The client controls frequency, gain, sample rate and ppm; these settings only give rtl_tcp its starting
values:

```yaml
plugins:
  rtltcp:
    enabled: true
    bind: localhost          # localhost | tailscale | all
    port: 1234
    sample_rate: 1024000     # 225001-300000 or 900001-3200000
    gain_db: 30              # omit for automatic gain
    ppm: 0
    frequency_mhz: 100
```

Network load is 16 bits per sample: about 16 Mbit/s at 1.024 MS/s and 38 Mbit/s at 2.4 MS/s. Over a
slow link rtl_tcp buffers and then drops samples; pick a lower rate in the client.

While the server runs it holds the shared dongle, so the other RTL-SDR receivers (and lora-spectrum)
cannot start. Stop releases it.

## Unattended serving

Without **Keep running**, the server stops after 10 minutes with no client connected and nobody
watching the tab. With it, it serves until you press Stop. The setting is saved as
`plugins.rtltcp.keep_running` and does not start the server after a reboot.

This is unreleased integration work. Tests use mocked processes; device and RF validation remains required.
