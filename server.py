#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["aiohttp>=3.11", "aiortc>=1.18,<2", "av>=14", "cryptography>=44", "ifaddr>=0.2", "segno>=1.6", "PyAudioWPatch>=0.2.12.9; sys_platform == 'win32'"]
# ///
"""Send PC sound to phones on the LAN over WebRTC, and their microphone back."""

import argparse
import asyncio
import base64
import hmac
import io
import ipaddress
import math
import re
import secrets
import shutil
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

WINDOWS = sys.platform == "win32"
if WINDOWS:
    import winaudio
else:
    import fcntl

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
PATH_CHECK_S = 3
END_S = 2
FUNNEL_WAIT_S = 5
MAX_PUBLIC_BODY = 64 * 1024
TAILSCALE = [ipaddress.ip_network(n) for n in ("100.64.0.0/10", "fd7a:115c:a1e0::/48")]
PUBLIC = web.AppKey("public", bool)
MIC_DEVICE = "CABLE Input"  # Windows: the virtual cable that phones play into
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
    if WINDOWS:
        yield None  # Windows has none; the speakers stay on
        return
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
    if WINDOWS:
        yield  # the virtual cable has to be installed already
        return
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


async def end(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        process.terminate()
    try:
        await asyncio.wait_for(process.wait(), END_S)
    except TimeoutError:
        process.kill()  # parec can hang when its sound device is gone
        await process.wait()


def announce_delay(ms: int) -> None:
    """Tell players how late the sound is heard, so they hold back the picture."""
    if WINDOWS:
        return  # Windows has no place to say it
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
    # (?<!\S): only try at the start of a word, or one endless word would keep the server busy.
    return re.sub(r"(?<!\S)\S+\.local(?= \d+ typ host)", ip, sdp)


def with_gateway(sdp: str) -> str:
    """If the PC is in the phone's hotspot, the phone is the gateway. It can't tell us itself:

    browsers hide its address there, and only offer the one from the mobile network.
    """
    gateway = default_gateway()
    if not gateway:
        return sdp
    lines = []
    for line in sdp.splitlines(keepends=True):
        lines.append(line)
        if line.startswith("a=candidate:") and reveal_host(line, gateway) != line:
            lines.append(reveal_host(line, gateway))
    return "".join(lines)


def default_gateway() -> str | None:
    if WINDOWS:
        routes = subprocess.run(
            ["route", "print", "-4", "0.0.0.0"], capture_output=True, text=True
        ).stdout.splitlines()
        found = [w for w in map(str.split, routes) if w[:2] == ["0.0.0.0", "0.0.0.0"] and len(w) >= 5]
        return min(found, key=lambda w: int(w[4]))[2] if found else None
    for line in Path("/proc/net/route").read_text().splitlines()[1:]:
        _, destination, gateway, *_ = line.split()
        if destination == "00000000" and gateway != "00000000":
            return socket.inet_ntoa(int(gateway, 16).to_bytes(4, sys.byteorder))
    return None


def is_tailscale(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False  # a hidden .local name
    return any(ip in network for network in TAILSCALE)


def without_tailscale(sdp: str) -> str:
    """Leave out Tailscale's addresses, so the sound takes the WiFi or the internet directly."""

    def keep(line: str) -> bool:
        if not line.startswith("a=candidate:"):
            return True
        words = line.split()
        return len(words) < 5 or not is_tailscale(words[4])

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


async def watch_path(pc: RTCPeerConnection, name: str) -> None:
    """Print which way the sound goes, again when a better one was found."""
    last = None
    while pc.connectionState == "connected":
        now = await path(pc)
        if now and now != last:
            print(f"{name}: sound goes {now}", flush=True)
            last = now
        await asyncio.sleep(PATH_CHECK_S)


async def path(pc: RTCPeerConnection) -> str | None:
    stats = await pc.getStats()
    transports = (s for s in stats.values() if s.type == "transport")
    selected = next((t.selectedCandidatePairId for t in transports), None)
    for pair in stats.values():
        if pair.type == "candidate-pair" and pair.id == selected:
            address = stats[pair.remoteCandidateId].address
            way = "in your network" if is_local(address) else "over the internet"
            return f"directly to {address}, {way}"
    return None


async def answer(request: web.Request, pc: RTCPeerConnection) -> web.Response:
    """Accept the phone's offer, or close the connection."""
    over_tailscale = is_tailscale(request.remote)  # then the phone has no better way
    try:
        try:
            body = await request.json()
            sdp = body["sdp"]
            if request.app[PUBLIC]:  # the caller is Tailscale, not the phone
                sdp = with_gateway(sdp)
            else:
                sdp = reveal_host(sdp, request.remote)
            if not over_tailscale:
                sdp = without_tailscale(sdp)
            offer = RTCSessionDescription(sdp=sdp, type=body["type"])
        except (ValueError, KeyError, TypeError):
            raise web.HTTPBadRequest(text="expected JSON with sdp and type")
        await pc.setRemoteDescription(offer)
        await pc.setLocalDescription(await pc.createAnswer())
    except Exception:
        await pc.close()
        raise
    sdp = pc.localDescription.sdp
    if not over_tailscale:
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
        if WINDOWS:
            recorder = winaudio.Recorder()
            try:
                await self.send(recorder.frames())
            finally:
                recorder.close()
            return
        await self.send(self.parec(source))

    async def parec(self, source: str):
        recorder = await asyncio.create_subprocess_exec(
            "parec",
            f"--device={source}",
            "--format=s16le",
            f"--rate={RATE}",
            "--channels=2",
            "--latency-msec=20",
            stdout=subprocess.PIPE,
        )
        try:
            while True:
                yield await recorder.stdout.readexactly(FRAME_BYTES)
        except asyncio.IncompleteReadError:
            raise RuntimeError("parec stopped, no more sound to send") from None
        finally:
            await end(recorder)

    async def send(self, frames) -> None:
        pts = 0
        async for pcm in frames:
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
                await watch_path(pc, caller(request))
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

    def __init__(self, device: str = MIC_DEVICE) -> None:
        self.phones: set[RTCPeerConnection] = set()
        self.playing: set[asyncio.Task] = set()
        self.previous = ""
        self.device = device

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
        if not self.phones and not WINDOWS:
            self.previous = pactl("get-default-source")
            pactl("set-default-source", MIC)
        self.phones.add(pc)

    def remove(self, pc: RTCPeerConnection) -> None:
        if pc not in self.phones:
            return
        self.phones.remove(pc)
        # Leave the default alone if the user picked another one meanwhile.
        if not WINDOWS and not self.phones and self.previous and pactl("get-default-source") == MIC:
            subprocess.run(["pactl", "set-default-source", self.previous])

    async def play(self, track: MediaStreamTrack) -> None:
        if WINDOWS:
            return await self.play_on_windows(track)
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
            await end(player)

    async def play_on_windows(self, track: MediaStreamTrack) -> None:
        try:
            cable = winaudio.MicrophoneOutput(self.device)
        except RuntimeError as e:
            print(f"microphone: {e}. Install a virtual cable, see the README.", flush=True)
            return
        to_mono = av.AudioResampler(format="s16", layout="mono", rate=RATE)
        try:
            while True:
                for frame in to_mono.resample(await track.recv()):
                    cable.write(bytes(frame.planes[0])[: frame.samples * 2])
        except MediaStreamError:
            pass  # the phone hung up
        finally:
            cable.close()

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


def lan_app(
    broadcaster: Broadcaster, microphone: Microphone, secret: str | None = None
) -> web.Application:
    app = web.Application(middlewares=[guard(secret)] if secret else [])
    app[PUBLIC] = False
    app.router.add_post("/offer", broadcaster.offer)
    app.router.add_post("/microphone", microphone.offer)
    app.router.add_post("/delay", delay)
    app.router.add_post("/problem", problem)
    app.router.add_get("/", index)
    app.router.add_static("/", BUILD)
    return app


def new_secret() -> str:
    """Only letters and digits, and their case doesn't matter, so its QR code stays small."""
    return base64.b32encode(secrets.token_bytes(16)).decode().rstrip("=").lower()


def guard(secret: str):
    """Everyone may load the page, but only the QR code's secret lets it do something."""
    expected = f"Bearer {secret}".encode().upper()

    @web.middleware
    async def check(request: web.Request, handler) -> web.StreamResponse:
        given = request.headers.get("Authorization", "").encode(errors="replace").upper()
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


def octants() -> list[str]:
    """Characters with 2x4 dots. The index has a bit for each dot, row by row from the top left."""
    older = {  # Unicode already had these, so they are missing from the block of octants
        0x00: " ", 0x01: "\U0001cea8", 0x02: "\U0001ceab", 0x03: "\U0001fb82", 0x05: "▘",
        0x0A: "▝", 0x0F: "▀", 0x14: "\U0001fbe6", 0x28: "\U0001fbe7", 0x3F: "\U0001fb85",
        0x40: "\U0001cea3", 0x50: "▖", 0x55: "▌", 0x5A: "▞", 0x5F: "▛", 0x80: "\U0001cea0",
        0xA0: "▗", 0xA5: "▚", 0xAA: "▐", 0xAF: "▜", 0xC0: "▂", 0xF0: "▄", 0xF5: "▙",
        0xFA: "▟", 0xFC: "▆", 0xFF: "█",
    }  # fmt: skip
    block = map(chr, range(0x1CD00, 0x1CDE6))
    return [older.get(dots) or next(block) for dots in range(256)]


def small_lines(code: segno.QRCode) -> list[str]:
    """Half as wide and high as segno's, but only newer terminals can show it."""
    chars = octants()
    light = [[not dark for dark in row] for row in code.matrix_iter(border=2)]
    size = len(light)
    return [
        "".join(
            chars[
                sum(
                    light[y + dot // 2][x + dot % 2] << dot
                    for dot in range(8)
                    if y + dot // 2 < size and x + dot % 2 < size
                )
            ]
            for x in range(0, size, 2)
        )
        for y in range(0, size, 4)
    ]


def qr_lines(title: str, url: str, small: bool) -> list[str]:
    # No error correction needed on a screen, and a smaller code is easier to scan.
    # They store capitals in less space, and neither address nor secret cares. Only # doesn't fit in.
    address, *secret = url.upper().split("#")
    parts = [address, "#", *secret] if secret else [address]
    code = segno.make(parts, error="l", boost_error=False, micro=False)  # phones can't read Micro QR
    if small:
        lines = small_lines(code)
    else:
        out = io.StringIO()
        code.terminal(out, border=1, compact=True)
        lines = out.getvalue().splitlines()
    width = max(map(len, (title, *lines)))
    return [line.ljust(width) for line in (title, *lines)]


def show(*codes: tuple[str, str], small: bool) -> None:
    """Print titles and links as QR codes, next to each other if they fit."""
    blocks = [qr_lines(title, url, small) for title, url in codes]
    gap = " " * 4
    if sum(len(b[0]) for b in blocks) + len(gap) * (len(blocks) - 1) > terminal_width():
        rows = [line for block in blocks for line in ("", *block)]
    else:
        rows = ["", *(gap.join(row) for row in zip_blocks(blocks))]
    print("\n".join(row.rstrip() for row in rows))
    for title, url in codes:
        print(f"{title}: {url}")
    print("Ctrl+C stops.", flush=True)


def zip_blocks(blocks: list[list[str]]):
    """Rows across all blocks, with blanks below the shorter ones."""
    for i in range(max(map(len, blocks))):
        yield [b[i] if i < len(b) else " " * len(b[0]) for b in blocks]


def terminal_width() -> int:
    return shutil.get_terminal_size().columns


class FunnelStopped(Exception):
    pass


async def funnel(port: int, opened: asyncio.Future[str]) -> None:
    """Put the port on the internet for as long as this runs."""
    process = await asyncio.create_subprocess_exec(
        # In the foreground, Tailscale closes the funnel when the command ends.
        # setpriv ends the command even if this server gets killed.
        *(() if WINDOWS else ("setpriv", "--pdeathsig", "TERM")),
        *("tailscale", "funnel", f"http://127.0.0.1:{port}"),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        # Ctrl+C is for this server, which then ends the command
        **(
            {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
            if WINDOWS
            else {"start_new_session": True}
        ),
    )
    public = False
    try:
        async for line in process.stdout:
            text = line.decode(errors="replace").rstrip()
            url = re.match(r"https://[\w.-]+\.ts\.net", text)
            if public and url:
                opened.set_result(url[0])
                public = False
            elif "Available on the internet" in text:
                public = True
            elif text and not text.startswith(("|--", "Press Ctrl+C")):
                print(f"tailscale: {text}", flush=True)
        raise FunnelStopped("Tailscale closed the public link, see its message above.")
    finally:
        await end(process)


async def show_public(
    wifi: tuple[str, str], opened: asyncio.Future[str], secret: str, small: bool
) -> None:
    """Show both codes together, but don't let bad internet hold up the WiFi one."""
    try:
        address = await asyncio.wait_for(asyncio.shield(opened), FUNNEL_WAIT_S)
        show(wifi, ("ANYWHERE ELSE", f"{address}/#{secret}"), small=small)
    except TimeoutError:
        show(wifi, small=small)
        print("Waiting for Tailscale to open the public link...", flush=True)
        show(("ANYWHERE ELSE", f"{await opened}/#{secret}"), small=small)


async def serve(
    port: int, bitrate: int, hum_db: float, source: str, public: bool, small_qr: bool, mic_device: str
) -> None:
    broadcaster = Broadcaster(bitrate, hum_db)
    microphone = Microphone(mic_device)
    # Two secrets, so the public link doesn't open the microphone to someone on the LAN.
    lan_secret = f"wifi-{new_secret()}" if public else None
    lan = web.AppRunner(lan_app(broadcaster, microphone, lan_secret))
    await lan.setup()
    runners = [lan]

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        if WINDOWS:  # its event loop has no add_signal_handler
            signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
        else:
            loop.add_signal_handler(sig, stop.set)

    audio = asyncio.create_task(broadcaster.run(source))
    tasks = {audio, asyncio.create_task(stop.wait())}
    codes = None
    try:
        ip = lan_ip()
        await web.TCPSite(lan, port=port + 1, ssl_context=https(ip)).start()
        url = f"https://{ip}:{port + 1}"
        if public:
            secret = new_secret()
            internet = web.AppRunner(public_app(broadcaster, secret))
            await internet.setup()
            runners.append(internet)
            # Only Tailscale on this PC can reach it, the LAN can't.
            await web.TCPSite(internet, host="127.0.0.1", port=port).start()
            opened = asyncio.get_running_loop().create_future()
            tasks.add(asyncio.create_task(funnel(port, opened)))
            # After the #, so browsers never send it along when they load the page.
            wifi = ("SAME WIFI", f"{url}/#{lan_secret}")
            codes = asyncio.create_task(show_public(wifi, opened, secret, small_qr))
        else:
            # HTTP sends browsers on to HTTPS, one port up.
            await web.TCPSite(lan, port=port).start()
            show(("Open on the phone", url), small=small_qr)
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        if codes:
            tasks.add(codes)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await broadcaster.close()
        await microphone.close()
        for runner in runners:
            await runner.cleanup()


def main() -> None:
    if WINDOWS:
        sys.stdout.reconfigure(encoding="utf-8")  # the QR codes are block characters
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
        "--mic-device",
        default=MIC_DEVICE,
        metavar="NAME",
        help="Windows: part of the name of the playback device that phones' microphones play "
        "into, normally a virtual cable (default: %(default)s)",
    )
    parser.add_argument(
        "--public",
        action="store_true",
        help="let phones listen from any network, through Tailscale Funnel; "
        "only the links in the QR codes work, and only until the server stops",
    )
    parser.add_argument(
        "--small-qr",
        action="store_true",
        help="make the QR codes half as wide and high; needs a terminal that knows Unicode 16",
    )
    args = parser.parse_args()
    if args.hum > 0:
        parser.error("--hum can't be above 0")
    if not (BUILD / "index.html").exists():
        parser.error("web page not built, run: pnpm -C web install && pnpm -C web build")

    if WINDOWS and args.source:
        parser.error("--source is for PulseAudio; Windows always records the default speakers")
    sink = nullcontext(args.source) if args.source else virtual_sink()
    try:
        with virtual_microphone(), sink as source:
            asyncio.run(
                serve(
                    args.port, args.bitrate * 1000, args.hum, source, args.public, args.small_qr, args.mic_device
                )
            )
    except FunnelStopped as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
