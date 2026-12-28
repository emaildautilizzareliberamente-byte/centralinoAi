"""Utility di resampling audio PCM 16-bit e registrazione WAV locale."""

import wave
from pathlib import Path
import numpy as np
from scipy.signal import butter, resample_poly, sosfilt


class StreamDownsampler24to8:
    """Downsampler stateful 24 kHz -> 8 kHz (3:1) senza click ai bordi dei chunk."""

    def __init__(self) -> None:
        self._sos = butter(4, 3400.0, btype="low", fs=24000.0, output="sos")
        self._zi = np.zeros((self._sos.shape[0], 2), dtype=np.float64)
        self._carry = np.empty(0, dtype=np.float64)
        self._byte_rem = b""

    def reset(self) -> None:
        self._zi.fill(0.0)
        self._carry = np.empty(0, dtype=np.float64)
        self._byte_rem = b""

    def process(self, pcm24k: bytes) -> bytes:
        if not pcm24k:
            return b""
        data = self._byte_rem + pcm24k
        usable_bytes = len(data) - (len(data) % 2)
        self._byte_rem = data[usable_bytes:]
        if usable_bytes == 0:
            return b""

        samples = np.frombuffer(data[:usable_bytes], dtype=np.int16).astype(np.float64)
        filtered, self._zi = sosfilt(self._sos, samples, zi=self._zi)

        if self._carry.size:
            filtered = np.concatenate([self._carry, filtered])

        usable_len = len(filtered) - (len(filtered) % 3)
        self._carry = filtered[usable_len:]
        if usable_len == 0:
            return b""

        decimated = filtered[:usable_len:3]
        return np.clip(decimated, -32768, 32767).astype(np.int16).tobytes()


def resample_pcm16(pcm_bytes: bytes, src_rate: int, dst_rate: int) -> bytes:
    """Converte audio PCM 16-bit signed LE mono da src_rate a dst_rate."""
    if not pcm_bytes or src_rate == dst_rate:
        return pcm_bytes

    samples = np.frombuffer(pcm_bytes, dtype=np.int16)
    if samples.size == 0:
        return b""

    # Rapporti esatti per i tassi telefonici usati con Gemini Live
    if src_rate == 8000 and dst_rate == 16000:
        up, down = 2, 1
    elif src_rate == 24000 and dst_rate == 8000:
        up, down = 1, 3
    elif src_rate == 16000 and dst_rate == 8000:
        up, down = 1, 2
    else:
        from math import gcd
        g = gcd(src_rate, dst_rate)
        up = dst_rate // g
        down = src_rate // g

    resampled = resample_poly(samples.astype(np.float32), up, down)
    resampled = np.clip(resampled, -32768, 32767).astype(np.int16)
    return resampled.tobytes()


class CallRecorder:
    """Salva la registrazione mono 8 kHz PCM 16-bit della chiamata su disco."""

    def __init__(self, path: Path, sample_rate: int = 8000):
        self.path = path
        self.sample_rate = sample_rate
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._wav = wave.open(str(self.path), "wb")
        self._wav.setnchannels(1)
        self._wav.setsampwidth(2)  # 16-bit
        self._wav.setframerate(sample_rate)
        self._closed = False

    def write_pcm8k(self, pcm_bytes: bytes) -> None:
        if not self._closed and pcm_bytes:
            self._wav.writeframesraw(pcm_bytes)

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._wav.close()


class OfficeAmbianceGenerator:
    """Genera un sottofondo acustico ambientale (office room tone / soft murmur) a 8kHz mono 16-bit."""

    def __init__(self, sample_rate: int = 8000, duration_sec: float = 10.0) -> None:
        self.sample_rate = sample_rate
        total_samples = int(sample_rate * duration_sec)
        rng = np.random.default_rng(42)
        white = rng.standard_normal(total_samples)
        # Filtro passa-banda (150Hz - 1800Hz) per un tono ovattato da ufficio
        sos = butter(2, [150.0, 1800.0], btype="band", fs=sample_rate, output="sos")
        filtered, _ = sosfilt(sos, white, zi=np.zeros((sos.shape[0], 2)))
        max_val = np.max(np.abs(filtered))
        normalized = filtered / max_val if max_val > 0 else filtered
        # Ampiezza ridotta per non coprire la voce (-30dB approx)
        self.buffer = (normalized * 280.0).astype(np.int16).tobytes()
        self.length = len(self.buffer)
        self.pointer = 0

    def get_chunk(self, num_bytes: int) -> bytes:
        if self.length == 0:
            return b"\x00" * num_bytes
        end = self.pointer + num_bytes
        if end <= self.length:
            chunk = self.buffer[self.pointer:end]
            self.pointer = end
            if self.pointer >= self.length:
                self.pointer = 0
            return chunk
        else:
            part1 = self.buffer[self.pointer:]
            remaining = num_bytes - len(part1)
            part2 = self.buffer[:remaining]
            self.pointer = remaining
            return part1 + part2

