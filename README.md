# Hear your PC on Bluetooth headphones, through your phone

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
- `--port 9000` uses ports 9000 and 9001. Normal is 8765 and 8766.

## For developers

`server.py` records the sound with `parec`, encodes it once as Opus and sends it to every phone over WebRTC. With `--public`, phone and PC find each other with Cloudflare's STUN server, which sees their addresses but no sound. The page in `web/` is made with SvelteKit.

`pnpm -C web dev --host` runs the page with live reload, next to a running `server.py`.

The tests need a running `server.py`, Chromium (`CHROMIUM=/usr/bin/chromium`) and `ffmpeg`:

- `node web/tests/e2e.mjs http://<PC address>:8765` checks the sound.
- `node web/tests/microphone.mjs http://<PC address>:8765` checks the microphone.
- `node web/tests/public.mjs '<"anywhere else" link>'` checks that `--public` keeps others out.

## License

[CC BY 4.0](LICENSE): use, change and share it, also commercially, as long as you credit hovercat.
