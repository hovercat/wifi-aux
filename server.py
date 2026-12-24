#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["aiohttp>=3.11", "aiortc>=1.18,<2", "av>=14", "segno>=1.6"]
# ///
"""Send PC sound to phones on the LAN over WebRTC."""

import argparse
import asyncio
import math
import re
import signal
import socket
import subprocess
from array import array
from contextlib import contextmanager
from fractions import Fraction
from pathlib import Path

import av
import segno
from aiohttp import web
from aiortc import (
    MediaStreamTrack,
    RTCConfiguration,
    RTCPeerConnection,
    RTCSessionDescription,
)

BUILD = Path(__file__).parent / "web" / "build"
SINK = "wifi_aux"
TAP = f"{SINK}_tap"  # swallows the sound that SINK passes on; recorded from here
RATE = 48000
FRAME = 960  # samples, 20 ms
FRAME_BYTES = FRAME * 2 * 2  # stereo s16
CAPTURE_MS = 40  # recorder latency plus one frame
MAX_DELAY_MS = 2000
SILENT = 33  # loudest sample that counts as silence, -60 dBFS
HUM_AFTER_S = 60  # of silence, then again and again
HUM_S = 1
HUM_HZ = 30
MAX_QUEUED = 5  # packets; a slow phone loses audio instead of gaining delay


def pactl(*args: str) -> str:
    return subprocess.run(
        ["pactl", *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def unload_sink() -> None:
    # Newest first: SINK without its TAP would play on the speakers.
    for line in reversed(pactl("list", "short", "modules").splitlines()):
        if f"sink_name={SINK}" in line:
            pactl("unload-module", line.split()[0])


@contextmanager
def virtual_sink():
    """Make a silent output device the default one, and undo that on exit."""
    unload_sink()  # left over from a crash
    previous = pactl("get-default-sink")
    try:
        pactl(
            "load-module",
            "module-null-sink",
            f"sink_name={TAP}",
            f"rate={RATE}",
            "channels=2",
            "sink_properties=device.description=wifi-aux-internal",
        )
        # A null sink can't announce a delay, a remap sink can.
        pactl(
            "load-module",
            "module-remap-sink",
            f"sink_name={SINK}",
            f"master={TAP}",
            "sink_properties=device.description=wifi-aux",
        )
        pactl("set-default-sink", SINK)
        yield f"{TAP}.monitor"
    finally:
        # Leave the default alone if the user picked another one meanwhile.
        if pactl("get-default-sink") == SINK and previous:
            subprocess.run(["pactl", "set-default-sink", previous])
        unload_sink()


def announce_delay(ms: int) -> None:
    """Tell players how late the sound is heard, so they hold back the picture."""
    subprocess.run(
        ["pw-cli", "set-param", SINK, "ProcessLatency", f"{{ ns = {ms * 1_000_000} }}"],
        check=True,
        capture_output=True,
    )


async def delay(request: web.Request) -> web.Response:
    try:
        ms = int((await request.json())["ms"])
    except (ValueError, KeyError, TypeError):
        raise web.HTTPBadRequest(text="expected JSON with ms")
    announce_delay(min(max(ms, 0) + CAPTURE_MS, MAX_DELAY_MS))
    return web.Response(status=204)


def reveal_host(sdp: str, ip: str) -> str:
    """Put the phone's IP in place of the random .local name browsers hide it behind.

    Resolving that name needs multicast, which often fails over WLAN.
    """
    return re.sub(r"\S+\.local(?= \d+ typ host)", ip, sdp)


class KeepAwake:
    """Hums briefly during long silence, because many Bluetooth speakers switch off without a signal.

    30 Hz at a low level: small speakers barely play it and ears barely hear it.
    """

    def __init__(self, level_db: float) -> None:
        peak = 32767 * 10 ** (level_db / 20)
        count = HUM_S * RATE
        hum = array("h")
        for i in range(count):
            fade = math.sin(math.pi * i / count) ** 2  # no click at either end
            sample = round(peak * fade * math.sin(2 * math.pi * HUM_HZ * i / RATE))
            hum.extend((sample, sample))
        self.hum = [hum[i : i + 2 * FRAME] for i in range(0, len(hum), 2 * FRAME)]
        self.wait = HUM_AFTER_S * RATE // FRAME
        self.silent_frames = 0

    def __call__(self, pcm: bytes) -> bytes:
        samples = memoryview(pcm).cast("h")
        if max(samples) > SILENT or min(samples) < -SILENT:
            self.silent_frames = 0
            return pcm
        position = self.silent_frames - self.wait
        self.silent_frames += 1
        if position < 0:
            return pcm
        if position == len(self.hum) - 1:
            self.silent_frames = 0
        return array("h", map(int.__add__, samples, self.hum[position])).tobytes()


class PhoneTrack(MediaStreamTrack):
    kind = "audio"

    def __init__(self) -> None:
        super().__init__()
        self.queue: asyncio.Queue[av.Packet] = asyncio.Queue(MAX_QUEUED)

    def push(self, packet: av.Packet) -> None:
        if self.queue.full():
            self.queue.get_nowait()
        self.queue.put_nowait(packet)

    async def recv(self) -> av.Packet:
        return await self.queue.get()


class Broadcaster:
    """Encodes the sound once and hands the packets to every phone."""

    def __init__(self, bitrate: int, hum_db: float) -> None:
        self.phones: dict[RTCPeerConnection, PhoneTrack] = {}
        self.keep_awake = KeepAwake(hum_db)
        self.encoder = av.CodecContext.create("libopus", "w")
        self.encoder.bit_rate = bitrate
        self.encoder.format = "s16"
        self.encoder.layout = "stereo"
        self.encoder.sample_rate = RATE
        self.encoder.time_base = Fraction(1, RATE)
        self.encoder.options = {"application": "audio"}

    async def run(self, source: str) -> None:
        recorder = await asyncio.create_subprocess_exec(
            "parec",
            f"--device={source}",
            "--format=s16le",
            f"--rate={RATE}",
            "--channels=2",
            "--latency-msec=20",
            stdout=subprocess.PIPE,
        )
        pts = 0
        try:
            while True:
                pcm = await recorder.stdout.readexactly(FRAME_BYTES)
                frame = av.AudioFrame(format="s16", layout="stereo", samples=FRAME)
                frame.planes[0].update(self.keep_awake(pcm))
                frame.sample_rate = RATE
                frame.time_base = Fraction(1, RATE)
                frame.pts = pts
                pts += FRAME
                for packet in self.encoder.encode(frame):
                    # The encoder starts below zero; RTP timestamps can't.
                    packet.pts += RATE
                    for track in self.phones.values():
                        track.push(packet)
        except asyncio.IncompleteReadError:
            raise RuntimeError("parec stopped, no more sound to send") from None
        finally:
            if recorder.returncode is None:
                recorder.terminate()
            await recorder.wait()

    async def offer(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
            sdp = reveal_host(body["sdp"], request.remote)
            offer = RTCSessionDescription(sdp=sdp, type=body["type"])
        except (ValueError, KeyError, TypeError):
            raise web.HTTPBadRequest(text="expected JSON with sdp and type")

        # No STUN server: everything stays on the LAN.
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        track = PhoneTrack()

        @pc.on("connectionstatechange")
        async def on_state() -> None:
            print(f"{request.remote}: {pc.connectionState}", flush=True)
            if pc.connectionState == "connected":
                self.phones[pc] = track
            elif pc.connectionState in ("failed", "closed"):
                self.phones.pop(pc, None)
                await pc.close()

        try:
            pc.addTrack(track)
            await pc.setRemoteDescription(offer)
            await pc.setLocalDescription(await pc.createAnswer())
        except Exception:
            await pc.close()
            raise
        answer = pc.localDescription
        return web.json_response({"sdp": answer.sdp, "type": answer.type})

    async def close(self) -> None:
        await asyncio.gather(*(pc.close() for pc in list(self.phones)))


def lan_ip() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))  # sends nothing, only picks a route
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"


async def index(_: web.Request) -> web.FileResponse:
    return web.FileResponse(BUILD / "index.html")


async def serve(port: int, bitrate: int, hum_db: float, source: str) -> None:
    broadcaster = Broadcaster(bitrate, hum_db)
    app = web.Application()
    app.router.add_post("/offer", broadcaster.offer)
    app.router.add_post("/delay", delay)
    app.router.add_get("/", index)
    app.router.add_static("/", BUILD)
    runner = web.AppRunner(app)
    await runner.setup()

    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)

    audio = asyncio.create_task(broadcaster.run(source))
    stopped = asyncio.create_task(stop.wait())
    try:
        await web.TCPSite(runner, port=port).start()
        url = f"http://{lan_ip()}:{port}"
        segno.make(url).terminal(compact=True)
        print(f"Open on the phone: {url}\nCtrl+C stops.", flush=True)
        await asyncio.wait({audio, stopped}, return_when=asyncio.FIRST_COMPLETED)
        if audio.done():
            audio.result()
    finally:
        audio.cancel()
        stopped.cancel()
        await asyncio.gather(audio, stopped, return_exceptions=True)
        await broadcaster.close()
        await runner.cleanup()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--bitrate", type=int, default=256, help="kbit/s")
    parser.add_argument(
        "--hum",
        type=float,
        default=-40,
        metavar="DB",
        help="level of the hum that keeps Bluetooth speakers awake, 0 is full volume "
        "(default: %(default)s)",
    )
    parser.add_argument(
        "--source",
        help="record this PulseAudio source instead of making a virtual output; "
        "@DEFAULT_MONITOR@ also keeps the PC speakers on",
    )
    args = parser.parse_args()
    if args.hum > 0:
        parser.error("--hum can't be above 0")
    if not (BUILD / "index.html").exists():
        parser.error("web page not built, run: pnpm -C web install && pnpm -C web build")

    if args.source:
        asyncio.run(serve(args.port, args.bitrate * 1000, args.hum, args.source))
    else:
        with virtual_sink() as source:
            asyncio.run(serve(args.port, args.bitrate * 1000, args.hum, source))


if __name__ == "__main__":
    main()
