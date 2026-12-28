# Hear your PC on Bluetooth headphones, through your phone

[![tests](https://github.com/hovercat/wifi-aux/actions/workflows/test.yml/badge.svg)](https://github.com/hovercat/wifi-aux/actions/workflows/test.yml) [![safety](https://github.com/hovercat/wifi-aux/actions/workflows/safety.yml/badge.svg)](https://github.com/hovercat/wifi-aux/actions/workflows/safety.yml) [![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/hovercat/wifi-aux/badge)](https://scorecard.dev/viewer/?uri=github.com/hovercat/wifi-aux)

Your PC has no Bluetooth, but your phone does? **wifi-aux** is an aux cable over WiFi.

For example, it's late, you want to watch a film on the PC, and your headphones are paired with your phone:

```text
 PC                               Phone
 +---------------------------+    +------------------+
 | $ ./server.py             |    |                  |
 |                           |    |     ( Stop )     |
 |   █▀▀▀▀▀█ ▄▀ █▀▀▀▀▀█      |    |                  |
 |   █ ███ █ ▀▄ █ ███ █      |    |     Playing      |
 |   █ ▀▀▀ █ █▀ █ ▀▀▀ █   scan    |                  |
 |   ▀▀▀▀▀▀▀ ▀▄ ▀▀▀▀▀▀▀   ------> |  Headphone delay |
 |   ▀█▄▀ ▄▀█▄▀▄ ▀█▄█▀▄      |    |  ----o---------  |
 |   █▀▀▀▀▀█ ▄█ ▀▄▀ ▄▀█      |    |                  |
 |   █ ███ █ █▄▀▄█▀▄▀▄▀      |    |  [ Use phone as  |
 |   ▀▀▀▀▀▀▀ ▀ ▀▀ ▀ ▀▀▀      |    |    microphone ]  |
 +---------------------------+    +------------------+
   the film plays silently          the sound goes to
                                    your headphones
```

There is no app to install: the phone only opens a web page.

- **Videos stay in sync.** The picture waits for the sound, in players that support it.
- **Your phone can be the PC's microphone.** It's off until you tap the button.
- **Bluetooth speakers stay awake.** Many turn off when it's quiet. A very low, quiet hum once a minute prevents that.
- **Friends can listen too,** even when they are [not on your WiFi](#listen-from-anywhere).

> [!IMPORTANT]
> **Code and documentation are written by AI.** They were made with lots of care, using Claude Opus 5.6 and [reply-alt](https://github.com/hovercat/reply-alt).

## Start

You need Linux with PipeWire, [uv](https://docs.astral.sh/uv/) and [pnpm](https://pnpm.io). In this folder, build the web page once:

```sh
pnpm -C web install
pnpm -C web build
```

Then start it:

```sh
./server.py
```

1. Scan the QR code. Phone and PC must be on the same WiFi or network.
2. Your browser warns you about the certificate, because your PC made it itself. Accept it. It asks only once.
3. If you hear nothing, tap **Start**.

Your PC's speakers are silent while it runs. Ctrl+C stops it and turns them back on.

**Picture and sound don't match?** The page measures the delay by itself, but not every phone knows how slow its Bluetooth is. Then move "Headphone delay" until they match.

**Who can listen?** Everyone on your WiFi who opens the page. They can also be your microphone, so don't use it like this in a café.

## On Windows

You need [uv](https://docs.astral.sh/uv/) and [pnpm](https://pnpm.io), but no PipeWire. Build the page and start it the same way:

```sh
pnpm -C web install
pnpm -C web build
uv run server.py
```

It records what your default speakers play. Your PC speakers stay on while it runs, because Windows has no silent output to switch to, and there is no "Headphone delay" setting.

**To use the phone as a microphone,** install a virtual audio cable such as [VB-CABLE](https://vb-audio.com/Cable/). The phone's sound plays into "CABLE Input", and programs record from "CABLE Output". Choose that as the microphone in each program, because Windows lets only you change the default one. If your cable has another name, pass part of it with `--mic-device`. Without a cable, everything else still works.

## Listen from anywhere

```sh
./server.py --public
```

You get two QR codes:

- **Same WiFi** opens the PC directly. Nothing goes over the internet, so a bad connection doesn't matter. Also use it when the phone is the PC's hotspot.
- **Anywhere else** works on any network, even on mobile data.

For the second one, your PC needs [Tailscale](https://tailscale.com), a program that gives the page a public address. The first time, it prints a link where you allow that.

- **Only people with a QR code or its link can listen.** The links change on every start and stop working when you press Ctrl+C.
- **"Anywhere else" can only listen.** The microphone needs the other code.
- **Listeners can find out your IP address,** because the encrypted sound goes directly from your PC to their phone.

**The sound stutters?** Raise "Buffer" on the page, or start with `--bitrate 96` to send less data.

**It never connects?** Some mobile and company networks block direct connections. Try another network.

**Tailscale says "Access denied"?** Allow your user to control it, once: `sudo tailscale set --operator=$USER`

## Options

- `--source @DEFAULT_MONITOR@` keeps the PC's speakers on too, but videos are no longer in sync.
- `--hum -30` makes the hum louder, if your speaker still turns off. Normal is `-40`.
- `--bitrate 96` sends less data. Normal is `256` kbit/s.
- `--small-qr` makes the QR codes about half as wide and high. If you see boxes or question marks instead, your terminal is too old for it.
- `--port 9000` uses ports 9000 and 9001. Normal is 8765 and 8766.

## For developers

`server.py` records the sound with `parec`, encodes it once as Opus and sends it to every phone over WebRTC. With `--public`, phone and PC find each other with Cloudflare's STUN server, which sees their addresses but no sound. The page in `web/` is made with SvelteKit.

`pnpm -C web dev --host` runs the page with live reload, next to a running `server.py`.

The tests need a running `server.py`, Chromium (`CHROMIUM=/usr/bin/chromium`) and `ffmpeg`:

- `node web/tests/e2e.mjs http://<PC address>:8765` checks the sound.
- `node web/tests/microphone.mjs http://<PC address>:8765` checks the microphone.
- `node web/tests/public.mjs '<"anywhere else" link>'` checks that `--public` keeps others out.

On every change, GitHub runs the first two with a virtual sound card, see `web/tests/ci.sh`. The third needs Tailscale, so run it yourself.

## Is it safe?

- **It records** the sound your PC plays, and your phone's microphone only after you tap the button.
- **It sends** the sound directly to the phones that opened the page, encrypted. With `--public`, Cloudflare and Tailscale help them find each other.
- **It changes** your PC's sound output while it runs, and puts it back when you stop it.

On every change, GitHub runs the tests, looks for passwords and keys in all commits, and checks the code for known kinds of security holes. The badges at the top show the result. The [OpenSSF Scorecard](https://scorecard.dev) is an outside check: it rates from 0 to 10 how carefully a project is run. None of this is a guarantee, so feel free to read the code. Found a hole? See [SECURITY.md](SECURITY.md).

## License

[CC BY 4.0](LICENSE): use, change and share it, also commercially, as long as you credit hovercat.
