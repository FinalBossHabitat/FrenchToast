"""Mix concurrent PCM sources into the single stream Discord accepts."""

from __future__ import annotations

import array
import asyncio
import logging
import queue
import threading
from dataclasses import dataclass, field

import discord

log = logging.getLogger(__name__)
FRAME_BYTES = 3840  # 20 ms, 48 kHz, stereo, signed 16-bit PCM


@dataclass(eq=False)
class MixerLayer:
    source: discord.AudioSource
    loop: asyncio.AbstractEventLoop
    finished: asyncio.Event
    frames: queue.Queue[bytes] = field(default_factory=lambda: queue.Queue(maxsize=12))
    stopped: threading.Event = field(default_factory=threading.Event)
    worker: threading.Thread | None = None

    def start(self) -> None:
        self.worker = threading.Thread(target=self._pump, name="audio-layer", daemon=True)
        self.worker.start()

    def _pump(self) -> None:
        try:
            while not self.stopped.is_set():
                frame = self.source.read()
                if not frame:
                    break
                while not self.stopped.is_set():
                    try:
                        self.frames.put(frame, timeout=0.1)
                        break
                    except queue.Full:
                        continue
        except Exception:
            log.exception("오디오 레이어 읽기 실패")
        finally:
            try:
                self.source.cleanup()
            except Exception:
                log.exception("오디오 레이어 정리 실패")
            self.loop.call_soon_threadsafe(self.finished.set)

    def stop(self) -> None:
        self.stopped.set()
        self.loop.call_soon_threadsafe(self.finished.set)
        try:
            self.source.cleanup()
        except Exception:
            pass


class AudioMixer(discord.AudioSource):
    """Non-blocking layer mixer. Each layer is read on its own worker thread."""

    def __init__(self) -> None:
        self._layers: set[MixerLayer] = set()
        self._lock = threading.Lock()
        self._closed = False

    def add(self, source: discord.AudioSource, loop: asyncio.AbstractEventLoop) -> MixerLayer:
        layer = MixerLayer(source=source, loop=loop, finished=asyncio.Event())
        with self._lock:
            if self._closed:
                source.cleanup()
                raise RuntimeError("오디오 믹서가 종료됐어요.")
            self._layers.add(layer)
        layer.start()
        return layer

    def remove(self, layer: MixerLayer) -> None:
        with self._lock:
            self._layers.discard(layer)
        layer.stop()

    def read(self) -> bytes:
        with self._lock:
            layers = tuple(self._layers)
        if not layers:
            return bytes(FRAME_BYTES)

        mixed = [0] * (FRAME_BYTES // 2)
        for layer in layers:
            try:
                frame = layer.frames.get_nowait()
            except queue.Empty:
                if layer.finished.is_set():
                    self.remove(layer)
                continue
            samples = array.array("h")
            samples.frombytes(frame[:FRAME_BYTES].ljust(FRAME_BYTES, b"\0"))
            for index, value in enumerate(samples):
                mixed[index] += value
        peak = max((abs(value) for value in mixed), default=0)
        if peak > 30000:
            gain = 30000 / peak
            mixed = [int(value * gain) for value in mixed]
        output = array.array("h", (max(-32768, min(32767, value)) for value in mixed))
        return output.tobytes()

    def is_opus(self) -> bool:
        return False

    def cleanup(self) -> None:
        with self._lock:
            self._closed = True
            layers = tuple(self._layers)
            self._layers.clear()
        for layer in layers:
            layer.stop()
