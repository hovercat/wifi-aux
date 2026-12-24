#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["aiohttp>=3.11", "aiortc>=1.18,<2", "av>=14", "cryptography>=44", "ifaddr>=0.2", "segno>=1.6"]
# ///
"""Send PC sound to phones on the LAN over WebRTC, and their microphone back."""

import argparse
import asyncio
import fcntl
import hmac
import ipaddress
import math
import re
import secrets
import signal
import socket
import ssl
import subprocess
import sys
from array import array
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path

import av
import ifaddr
import segno
from aiohttp import web
from aiortc import (
    MediaStreamTrack,
    RTCConfiguration,
    RTCIceServer,
    RTCPeerConnection,
    RTCSessionDescription,
)
from aiortc.mediastreams import MediaStreamError
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

BUILD = Path(__file__).parent / "web" / "build"
CERTS = Path(__file__).parent / ".cert"
SINK = "wifi_aux"
TAP = f"{SINK}_tap"  # swallows the sound that SINK passes on; recorded from here
MIC = f"{SINK}_mic"
MIC_TAP = f"{MIC}_tap"  # phones play into it, MIC hands it to programs
MIC_PIPE_BYTES = 4096  # about 40 ms; a full pipe drops sound instead of gaining delay
RATE = 48000
FRAME = 960  # samples, 20 ms
FRAME_BYTES = FRAME * 2 * 2  # stereo s16
CAPTURE_MS = 40  # recorder latency plus one frame
MAX_DELAY_MS = 2000
SILENT = 33  # loudest sample that counts as silence, -60 dBFS
HUM_AFTER_S = 60  # of silence, then again and again
HUM_S = 1
HUM_HZ = 30
STUN = "stun:stun.cloudflare.com:3478"  # same in web/src/lib/webrtc.ts
MAX_PUBLIC_PHONES = 10
MAX_PUBLIC_BODY = 64 * 1024
TAILSCALE = [ipaddress.ip_network(n) for n in ("100.64.0.0/10", "fd7a:115c:a1e0::/48")]
PUBLIC = web.AppKey("public", bool)
MAX_QUEUED = 5  # packets; a slow phone loses audio instead of gaining delay


def pactl(*args: str) -> str:
    return subprocess.run(
        ["pactl", *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def unload(*names: str) -> None:
    # Newest first: SINK without its TAP would play on the speakers.
    for line in reversed(pactl("list", "short", "modules").splitlines()):
        words = line.split()
        if any(f"{kind}_name={name}" in words for name in names for kind in ("sink", "source")):
            pactl("unload-module", words[0])


@contextmanager
def virtual_sink():
    """Make a silent output device the default one, and undo that on exit."""
    unload(SINK, TAP)  # left over from a crash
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
        unload(SINK, TAP)


@contextmanager
def virtual_microphone():
    """An input device for programs. Silent until a phone lends its microphone."""
    unload(MIC, MIC_TAP)  # left over from a crash
    try:
        pactl(
            "load-module",
            "module-null-sink",
            f"sink_name={MIC_TAP}",
            f"rate={RATE}",
            "channels=1",
            "channel_map=mono",
            "sink_properties=device.description=wifi-aux-microphone-internal",
        )
        pactl(
            "load-module",
            "module-remap-source",
            f"source_name={MIC}",
            f"master={MIC_TAP}.monitor",
            "source_properties=device.description=wifi-aux-microphone",
        )
        yield
    finally:
        unload(MIC, MIC_TAP)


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


async def problem(request: web.Request) -> web.Response:
    print(f"{request.remote} says: {(await request.text())[:300]!r}", flush=True)
    return web.Response(status=204)


def reveal_host(sdp: str, ip: str) -> str:
    """Put the phone's IP in place of the random .local name browsers hide it behind.

    Resolving that name needs multicast, which often fails over WLAN.
    """
    return re.sub(r"\S+\.local(?= \d+ typ host)", ip, sdp)


def without_tailscale(sdp: str) -> str:
    """Leave out Tailscale's addresses, so the sound takes the WiFi or the internet directly."""

    def keep(line: str) -> bool:
        if not line.startswith("a=candidate:"):
            return True
        try:
            ip = ipaddress.ip_address(line.split()[4])
        except (ValueError, IndexError):
            return True  # a hidden .local name
        return not any(ip in network for network in TAILSCALE)

    return "".join(line for line in sdp.splitlines(keepends=True) if keep(line))


def is_local(address: str) -> bool:
    """Is it in one of the networks this PC is in?"""
    ip = ipaddress.ip_address(address)
    for adapter in ifaddr.get_adapters():
        for own in adapter.ips:
            host = own.ip if own.is_IPv4 else own.ip[0]
            if ip in ipaddress.ip_network(f"{host}/{own.network_prefix}", strict=False):
                return True
    return False


async def path(pc: RTCPeerConnection) -> str:
    """Say which way the sound goes."""
    stats = await pc.getStats()
    for pair in stats.values():
        if pair.type == "candidate-pair" and pair.nominated:
            address = stats[pair.remoteCandidateId].address
            way = "in your network" if is_local(address) else "over the internet"
            return f"directly to {address}, {way}"
    return "path unknown"


async def answer(request: web.Request, pc: RTCPeerConnection) -> web.Response:
    """Accept the phone's offer, or close the connection."""
    try:
        try:
            body = await request.json()
            sdp = body["sdp"]
            if request.app[PUBLIC]:  # the caller is Tailscale, not the phone
                sdp = without_tailscale(sdp)
            else:
                sdp = reveal_host(sdp, request.remote)
            offer = RTCSessionDescription(sdp=sdp, type=body["type"])
        except (ValueError, KeyError, TypeError):
            raise web.HTTPBadRequest(text="expected JSON with sdp and type")
        await pc.setRemoteDescription(offer)
        await pc.setLocalDescription(await pc.createAnswer())
    except Exception:
        await pc.close()
        raise
    sdp = pc.localDescription.sdp
    if request.app[PUBLIC]:
        sdp = without_tailscale(sdp)
    return web.json_response({"sdp": sdp, "type": pc.localDescription.type})


def connection(public: bool) -> RTCPeerConnection:
    # Without a STUN server everything stays on the LAN.
    servers = [RTCIceServer(urls=STUN)] if public else []
    return RTCPeerConnection(RTCConfiguration(iceServers=servers))


def caller(request: web.Request) -> str:
    if request.app[PUBLIC]:
        return request.headers.get("X-Forwarded-For", "unknown")  # set by Tailscale
    return request.remote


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
        self.connections: set[RTCPeerConnection] = set()  # also those still connecting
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
        public = request.app[PUBLIC]
        if public and len(self.connections) >= MAX_PUBLIC_PHONES:
            raise web.HTTPServiceUnavailable(text="too many phones")
        pc = connection(public)
        self.connections.add(pc)
        track = PhoneTrack()
        pc.addTrack(track)

        @pc.on("connectionstatechange")
        async def on_state() -> None:
            print(f"{caller(request)}: {pc.connectionState}", flush=True)
            if pc.connectionState == "connected":
                self.phones[pc] = track
                print(f"{caller(request)}: sound goes {await path(pc)}", flush=True)
            elif pc.connectionState in ("failed", "closed"):
                self.phones.pop(pc, None)
                self.connections.discard(pc)
                await pc.close()

        try:
            return await answer(request, pc)
        except BaseException:
            self.connections.discard(pc)
            raise

    async def close(self) -> None:
        await asyncio.gather(*(pc.close() for pc in list(self.connections)))


class Microphone:
    """Plays the phones' microphones into MIC, the default input while one is on."""

    def __init__(self) -> None:
        self.phones: set[RTCPeerConnection] = set()
        self.playing: set[asyncio.Task] = set()
        self.previous = ""

    async def offer(self, request: web.Request) -> web.Response:
        pc = connection(public=False)

        @pc.on("track")
        def on_track(track: MediaStreamTrack) -> None:
            if track.kind == "audio":
                task = asyncio.create_task(self.play(track))
                self.playing.add(task)
                task.add_done_callback(self.playing.discard)

        @pc.on("connectionstatechange")
        async def on_state() -> None:
            print(f"{request.remote} microphone: {pc.connectionState}", flush=True)
            if pc.connectionState == "connected":
                self.add(pc)
            elif pc.connectionState in ("failed", "closed"):
                self.remove(pc)
                await pc.close()

        return await answer(request, pc)

    def add(self, pc: RTCPeerConnection) -> None:
        if not self.phones:
            self.previous = pactl("get-default-source")
            pactl("set-default-source", MIC)
        self.phones.add(pc)

    def remove(self, pc: RTCPeerConnection) -> None:
        if pc not in self.phones:
            return
        self.phones.remove(pc)
        # Leave the default alone if the user picked another one meanwhile.
        if not self.phones and self.previous and pactl("get-default-source") == MIC:
            subprocess.run(["pactl", "set-default-source", self.previous])

    async def play(self, track: MediaStreamTrack) -> None:
        player = await asyncio.create_subprocess_exec(
            "pacat",
            "--playback",
            "--raw",
            f"--device={MIC_TAP}",
            "--format=s16le",
            f"--rate={RATE}",
            "--channels=1",
            "--latency-msec=20",
            stdin=subprocess.PIPE,
        )
        pipe = player.stdin.transport
        fcntl.fcntl(pipe.get_extra_info("pipe"), fcntl.F_SETPIPE_SZ, MIC_PIPE_BYTES)
        to_mono = av.AudioResampler(format="s16", layout="mono", rate=RATE)
        try:
            while player.returncode is None:
                for frame in to_mono.resample(await track.recv()):
                    if pipe.get_write_buffer_size() == 0:
                        player.stdin.write(bytes(frame.planes[0])[: frame.samples * 2])
        except MediaStreamError:
            pass  # the phone hung up
        finally:
            if player.returncode is None:
                player.terminate()
            await player.wait()

    async def close(self) -> None:
        for pc in list(self.phones):
            self.remove(pc)
            await pc.close()
        for task in list(self.playing):
            task.cancel()
        await asyncio.gather(*self.playing, return_exceptions=True)


def lan_ip() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))  # sends nothing, only picks a route
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def https(ip: str) -> ssl.SSLContext:
    """Browsers only give the microphone to HTTPS pages, so sign a certificate ourselves.

    It is kept, so the phone has to accept it only once.
    """
    path = CERTS / f"{ip}.pem"
    if not path.exists():
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "wifi-aux")])
        now = datetime.now(timezone.utc)
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=3650))
            .add_extension(
                x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(ip))]),
                critical=False,
            )
            .sign(key, hashes.SHA256())
        )
        CERTS.mkdir(mode=0o700, exist_ok=True)
        path.touch(mode=0o600)
        path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
            + cert.public_bytes(serialization.Encoding.PEM)
        )
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(path)
    return context


async def index(request: web.Request) -> web.StreamResponse:
    if not request.secure:
        raise web.HTTPFound(request.url.with_scheme("https").with_port(request.url.port + 1))
    return web.FileResponse(BUILD / "index.html")


def lan_app(broadcaster: Broadcaster, microphone: Microphone) -> web.Application:
    app = web.Application()
    app[PUBLIC] = False
    app.router.add_post("/offer", broadcaster.offer)
    app.router.add_post("/microphone", microphone.offer)
    app.router.add_post("/delay", delay)
    app.router.add_post("/problem", problem)
    app.router.add_get("/", index)
    app.router.add_static("/", BUILD)
    return app


def guard(secret: str):
    """Everyone may load the page, but only the QR code's secret lets it do something."""
    expected = f"Bearer {secret}".encode()

    @web.middleware
    async def check(request: web.Request, handler) -> web.StreamResponse:
        given = request.headers.get("Authorization", "").encode(errors="replace")
        if request.method not in ("GET", "HEAD") and not hmac.compare_digest(given, expected):
            raise web.HTTPUnauthorized(text="wrong secret")
        return await handler(request)

    return check


async def protect_page(request: web.Request, response: web.StreamResponse) -> None:
    response.headers["Content-Security-Policy"] = "frame-ancestors 'none'; base-uri 'none'"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"


def public_app(broadcaster: Broadcaster, secret: str) -> web.Application:
    """For the internet: phones can only listen, so no microphone here."""

    async def page(request: web.Request) -> web.FileResponse:
        return web.FileResponse(BUILD / "index.html")

    app = web.Application(middlewares=[guard(secret)], client_max_size=MAX_PUBLIC_BODY)
    app[PUBLIC] = True
    app.on_response_prepare.append(protect_page)
    app.router.add_post("/offer", broadcaster.offer)
    app.router.add_post("/delay", delay)
    app.router.add_get("/", page)
    app.router.add_static("/", BUILD)
    return app


def show(url: str) -> None:
    segno.make(url).terminal(compact=True)
    print(f"Open on the phone: {url}\nCtrl+C stops.", flush=True)


class FunnelStopped(Exception):
    pass


async def funnel(port: int, secret: str) -> None:
    """Put the port on the internet for as long as this runs."""
    process = await asyncio.create_subprocess_exec(
        # In the foreground, Tailscale closes the funnel when the command ends.
        # setpriv ends the command even if this server gets killed.
        *("setpriv", "--pdeathsig", "TERM"),
        *("tailscale", "funnel", f"http://127.0.0.1:{port}"),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,  # Ctrl+C is for this server, which then ends the command
    )
    public = False
    try:
        async for line in process.stdout:
            text = line.decode(errors="replace").rstrip()
            url = re.match(r"https://[\w.-]+\.ts\.net", text)
            if public and url:
                # After the #, so browsers never send it along when they load the page.
                show(f"{url[0]}/#{secret}")
                public = False
            elif "Available on the internet" in text:
                public = True
            elif text and not text.startswith(("|--", "Press Ctrl+C")):
                print(f"tailscale: {text}", flush=True)
        raise FunnelStopped("Tailscale closed the public link, see its message above.")
    finally:
        if process.returncode is None:
            process.terminate()
        await process.wait()


async def serve(port: int, bitrate: int, hum_db: float, source: str, public: bool) -> None:
    broadcaster = Broadcaster(bitrate, hum_db)
    microphone = Microphone()
    secret = secrets.token_urlsafe(16)
    app = public_app(broadcaster, secret) if public else lan_app(broadcaster, microphone)
    runner = web.AppRunner(app)
    await runner.setup()

    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)

    audio = asyncio.create_task(broadcaster.run(source))
    tasks = {audio, asyncio.create_task(stop.wait())}
    try:
        if public:
            # Only Tailscale on this PC can reach it, the LAN can't.
            await web.TCPSite(runner, host="127.0.0.1", port=port).start()
            tasks.add(asyncio.create_task(funnel(port, secret)))
        else:
            ip = lan_ip()
            await web.TCPSite(runner, port=port).start()
            # HTTP sends browsers on to HTTPS, one port up.
            await web.TCPSite(runner, port=port + 1, ssl_context=https(ip)).start()
            show(f"https://{ip}:{port + 1}")
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await broadcaster.close()
        await microphone.close()
        await runner.cleanup()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--port", type=int, default=8765, help="for HTTP, which only leads to HTTPS on the next port"
    )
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
    parser.add_argument(
        "--public",
        action="store_true",
        help="let phones listen from any network, through Tailscale Funnel; "
        "only the link in the QR code works, and only until the server stops",
    )
    args = parser.parse_args()
    if args.hum > 0:
        parser.error("--hum can't be above 0")
    if not (BUILD / "index.html").exists():
        parser.error("web page not built, run: pnpm -C web install && pnpm -C web build")

    microphone = nullcontext() if args.public else virtual_microphone()
    sink = nullcontext(args.source) if args.source else virtual_sink()
    try:
        with microphone, sink as source:
            asyncio.run(serve(args.port, args.bitrate * 1000, args.hum, source, args.public))
    except FunnelStopped as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
