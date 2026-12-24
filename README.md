# wifi-aux

An aux cable over WiFi. Turns a phone into a Bluetooth dongle for the PC: PC sound → WLAN → phone → Bluetooth headphones.

## Use

```sh
pnpm -C web install && pnpm -C web build   # once, and after changes in web/
./server.py
```

Scan the QR code, tap Start. While it runs, the PC has an output device called "wifi-aux" which is the default; the PC speakers stay silent. Ctrl+C restores the old default.

**Video sync:** the phone reports how late its sound is, and players that honour the output's latency hold back the picture. The phone can't measure Bluetooth, so set "Headphone delay" on the page once by eye.

**Speaker stays awake:** many Bluetooth speakers turn off when it's quiet for long. After every minute of silence, the server plays a one-second hum, so deep and quiet that you shouldn't hear it.

- `--source @DEFAULT_MONITOR@`: no virtual device, PC speakers keep playing too, no video sync
- `--bitrate 256`: Opus bitrate in kbit/s
- `--port 8765`
- `--hum -40`: level of the hum in dB. If your speaker still turns off, try `--hum -30`.

Needs `uv`, `pnpm`, and PipeWire with `pactl`, `parec` and `pw-cli`.

There is no password: anyone on the LAN who opens the page hears the PC.

## How

`server.py` records the device with `parec`, encodes Opus once, and sends it over WebRTC (aiortc) to every connected phone. It also serves the built SvelteKit page. WebRTC because it plays on plain `http://`; AudioWorklet would need HTTPS.

## Develop

- `pnpm -C web dev --host` proxies `/offer` and `/delay` to a running `server.py`.
- `node web/tests/e2e.mjs http://<lan-ip>:8765` plays test tones and checks what a browser receives. Needs `ffmpeg`, `paplay` and Chromium (`CHROMIUM=/usr/bin/chromium`).
