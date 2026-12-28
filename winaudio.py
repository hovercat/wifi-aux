"""Windows sound for server.py: record what the PC plays (WASAPI loopback), and play phones into a virtual cable."""

import asyncio
import queue
import threading
from array import array

import av
import pyaudiowpatch as pyaudio

RATE = 48000
FRAME = 960  # samples, 20 ms
FRAME_BYTES = FRAME * 2 * 2  # stereo s16
MAX_BUFFER = 5 * FRAME_BYTES  # 100 ms; more than that is dropped, so the delay can't grow


def loopback(audio: pyaudio.PyAudio) -> dict:
    """The recordable twin of the default speakers."""
    wasapi = audio.get_host_api_info_by_type(pyaudio.paWASAPI)
    speakers = audio.get_device_info_by_index(wasapi["defaultOutputDevice"])
    if speakers.get("isLoopbackDevice"):
        return speakers
    for twin in audio.get_loopback_device_info_generator():
        if speakers["name"] in twin["name"]:
            return twin
    raise RuntimeError(f"no loopback device for {speakers['name']!r}")


def to_stereo(pcm: bytes, channels: int) -> bytes:
    """Keep the front left and right channels of anything with more than two."""
    if channels == 2:
        return pcm
    samples = array("h")
    samples.frombytes(pcm)
    if channels == 1:
        return array("h", (s for s in samples for _ in (0, 1))).tobytes()
    out = array("h", bytes(len(samples) // channels * 4))
    out[0::2] = samples[0::channels]
    out[1::2] = samples[1::channels]
    return out.tobytes()


class Recorder:
    """Stereo s16 at 48 kHz in frames of 20 ms. Silence when nothing plays: WASAPI sends nothing then."""

    def __init__(self) -> None:
        self.audio = pyaudio.PyAudio()
        self.device = loopback(self.audio)
        self.channels = self.device["maxInputChannels"]
        self.rate = int(self.device["defaultSampleRate"])
        self.buffer = bytearray()
        self.lock = threading.Lock()
        self.resampler = (
            None
            if self.rate == RATE
            else av.AudioResampler(format="s16", layout="stereo", rate=RATE)
        )
        self.stream = self.audio.open(
            format=pyaudio.paInt16,
            channels=self.channels,
            rate=self.rate,
            input=True,
            input_device_index=self.device["index"],
            frames_per_buffer=self.rate // 50,
            stream_callback=self.on_data,
        )

    def on_data(self, data: bytes, frames: int, time_info, status):
        pcm = to_stereo(data, self.channels)
        if self.resampler:
            frame = av.AudioFrame(format="s16", layout="stereo", samples=len(pcm) // 4)
            frame.planes[0].update(pcm)
            frame.sample_rate = self.rate
            pcm = b"".join(bytes(f.planes[0])[: f.samples * 4] for f in self.resampler.resample(frame))
        with self.lock:
            self.buffer += pcm
            del self.buffer[:-MAX_BUFFER]
        return None, pyaudio.paContinue

    async def frames(self):
        """One frame every 20 ms, on a clock of our own."""
        loop = asyncio.get_running_loop()
        next_at = loop.time()
        while True:
            next_at += FRAME / RATE
            await asyncio.sleep(max(0, next_at - loop.time()))
            with self.lock:
                pcm = bytes(self.buffer[:FRAME_BYTES])
                del self.buffer[:FRAME_BYTES]
            yield pcm.ljust(FRAME_BYTES, b"\0")

    def close(self) -> None:
        self.stream.close()
        self.audio.terminate()


def find_output(audio: pyaudio.PyAudio, name: str) -> dict | None:
    """The playback device whose name contains NAME, preferring the old MME interface, which converts formats."""
    found = [
        d
        for d in (audio.get_device_info_by_index(i) for i in range(audio.get_device_count()))
        if name.lower() in d["name"].lower() and d["maxOutputChannels"] > 0
    ]
    mme = audio.get_host_api_info_by_type(pyaudio.paMME)["index"]
    return next((d for d in found if d["hostApi"] == mme), found[0] if found else None)


class MicrophoneOutput:
    """Plays mono s16 at 48 kHz into a virtual cable. Programs record from the other end of it."""

    def __init__(self, name: str) -> None:
        self.audio = pyaudio.PyAudio()
        device = find_output(self.audio, name)
        if device is None:
            self.audio.terminate()
            raise RuntimeError(f"no playback device with {name!r} in its name")
        self.stream = self.audio.open(
            format=pyaudio.paInt16,
            channels=1,
            rate=RATE,
            output=True,
            output_device_index=device["index"],
            frames_per_buffer=FRAME,
        )
        self.pending: queue.Queue[bytes | None] = queue.Queue(maxsize=5)  # a full queue drops sound
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self) -> None:
        while (chunk := self.pending.get()) is not None:
            self.stream.write(chunk)

    def write(self, pcm: bytes) -> None:
        try:
            self.pending.put_nowait(pcm)
        except queue.Full:
            pass

    def close(self) -> None:
        self.pending.put(None)
        self.thread.join(2)
        self.stream.close()
        self.audio.terminate()
